"""Heat transfer analysis (analyze_heat): conditions, solver input, result readers, heat flows and the
time series, without FreeCAD.

The end-to-end tests at the bottom run the real Gmsh and CalculiX when they are on PATH (a fake object
stands in for FreeCAD); they are skipped otherwise. tests/freecad/test_heat_freecad.py runs the tool on
real FreeCAD parts against textbook formulas."""

import math
from array import array

import pytest
from pytest import approx

from openfillet.tools import ToolError, build_registry
from openfillet.tools import fem, heat, heat_tools
from openfillet.tools import materials as mat
from test_fem import HAVE_SOLVER, FakeObj, tet_msh
from test_fem import box  # noqa: F401  (a fixture: a box part without FreeCAD)

SIGMA = 5.670374419e-8  # W/(m^2 K^4)
K_S235 = mat.BY_KEY["steel-s235"].thermal_conductivity_w_m_k  # W/(m K), from the material library


def tet():
    """One 10-node tetrahedron with corners at the origin and 10 mm along x, y and z. Face1 is the plane
    z = 0, Face2 y = 0, Face4 x = 0 (50 mm^2 each) and Face3 the slanted one (86.6 mm^2)."""
    return fem.read_msh(tet_msh())


def field(mesh, f):
    return {n: f(*mesh.nodes[n]) for n in mesh.used_nodes()}


ALU = heat.ThermalMaterial("Aluminium", 167.0, 896.0, 2700.0)


# ----------------------------------------------------------------------
# conditions
# ----------------------------------------------------------------------

def test_conditions_describe_themselves_and_list_their_faces():
    cond = heat.Conditions([heat.FixedTemperature([1], 80.0)], [heat.Convection([3, 4], 25.0)],
                           [heat.HeatFlux([2], power=2.0), heat.HeatFlux([5], flux=5000.0)],
                           [heat.Radiation([3], 0.9, 30.0)], 1.5)
    assert cond.faces() == [1, 2, 3, 4, 5]
    assert cond.describe() == [
        "Face1: held at 80 °C", "Face3, Face4: convection, 25 W/(m²·K) to 20 °C",
        "Face2: heat flux, 2 W in total", "Face5: heat flux, 5000 W/m²",
        "Face3: radiation, emissivity 0.9 to 30 °C", "heat source, 1.5 W generated evenly in the solid"]
    heat.check_conditions(cond, False)
    assert heat.face_names(list(range(1, 10)), 3) == "Face1, Face2, Face3 and 6 more"


def test_conditions_without_an_answer_are_refused():
    flux = [heat.HeatFlux([2], power=2.0)]
    with pytest.raises(ToolError, match="no thermal conditions: give temperatures"):
        heat.check_conditions(heat.Conditions(), False)
    # heat in and nothing that takes it out: no steady state; the message says what to add
    with pytest.raises(ToolError, match="nothing takes the heat away.*Add convection.*5-10.*radiation.*temperatures"):
        heat.check_conditions(heat.Conditions(heat_flux=flux), False)
    with pytest.raises(ToolError, match="nothing takes the heat away"):
        heat.check_conditions(heat.Conditions(heat_source_w=3.0), False)
    heat.check_conditions(heat.Conditions(heat_flux=flux), True)  # over time it simply warms
    heat.check_conditions(heat.Conditions(heat_flux=flux, radiation=[heat.Radiation([1], 0.9)]), False)
    with pytest.raises(ToolError, match=r"temperatures\[2\]: Face1 has two temperatures"):
        heat.check_conditions(heat.Conditions([heat.FixedTemperature([1], 5), heat.FixedTemperature([1], 9)]), False)
    with pytest.raises(ToolError, match=r"convection\[1\]: Face1 is held at a temperature"):
        heat.check_conditions(heat.Conditions([heat.FixedTemperature([1], 5)], [heat.Convection([1], 10)]), False)
    with pytest.raises(ToolError, match=r"heat_flux\[2\]: Face2 is in two heat_flux entries"):
        heat.check_conditions(heat.Conditions([heat.FixedTemperature([1], 5)], heat_flux=flux + flux), False)
    # convection, radiation and a heat flux can share a face
    heat.check_conditions(heat.Conditions([], [heat.Convection([2], 10)], flux, [heat.Radiation([2], 0.5)]), False)


def test_expected_range_and_its_warning():
    held, air = [heat.FixedTemperature([1], 100.0)], [heat.Convection([2], 10.0, 20.0)]
    assert heat.expected_range(heat.Conditions(held, air), None) == (20.0, 100.0)
    assert heat.expected_range(heat.Conditions(held, air), 150.0) == (20.0, 150.0)
    # heat going in can make it hotter than anything around it, heat taken out colder
    assert heat.expected_range(heat.Conditions(held, air, [heat.HeatFlux([3], power=1.0)]), None) == (20.0, None)
    assert heat.expected_range(heat.Conditions(held, air, heat_source_w=-1.0), None) == (None, 100.0)
    assert heat.expected_range(heat.Conditions(heat_flux=[heat.HeatFlux([3], flux=1.0)]), None) == (None, None)
    assert heat.range_warnings(19.99, 100.0, (20.0, 100.0), False) == []
    steady = heat.range_warnings(15.0, 100.0, (20.0, 100.0), False)
    assert len(steady) == 1 and "5 K below what the conditions allow (the coldest is 20 °C)" in steady[0]
    assert steady[0].endswith("Use a finer mesh.")
    over = heat.range_warnings(20.0, 103.0, (20.0, 100.0), True)
    assert "3 K above" in over[0] and "first moments" in over[0] and "later steps are not affected" in over[0]
    assert heat.range_warnings(-50.0, 500.0, (None, None), True) == []
    assert "0.5 W/(m²·K) is unusual" in heat.coefficient_warnings(heat.Conditions([], [heat.Convection([1], 0.5)]))[0]
    assert heat.coefficient_warnings(heat.Conditions([], [heat.Convection([1], 8.0)])) == []


# ----------------------------------------------------------------------
# element faces and integration points
# ----------------------------------------------------------------------

def test_boundary_triangles_know_their_element_face():
    mesh = tet()
    # CalculiX numbers a tetrahedron's faces S1 (nodes 1-2-3), S2 (1-4-2), S3 (2-4-3), S4 (3-4-1)
    assert heat.element_faces(mesh) == [(1, 1), (1, 2), (1, 3), (1, 4)]
    mesh.tris.append((1, 2, 99, 5, 98, 97))
    mesh.tri_face.append(9)
    with pytest.raises(ToolError, match="surface triangle without a volume element"):
        heat.element_faces(mesh)


def test_face_integration_is_exact_for_flat_faces_and_quadratic_fields():
    mesh = tet()
    surf = heat.surface(mesh, [1, 3])
    assert surf.area([1]) == approx(50.0) and surf.area([3]) == approx(math.sqrt(3) / 4 * 200)
    assert surf.area([2]) == 0 and sorted(surf.tris) == [1, 3]  # only the faces asked for
    for _w, n in surf.points[surf.tris[1][0]]:
        assert sum(n) == approx(1.0)
    # the mean of T = x + 2 y + 3 z over the triangle (0,0), (10,0), (0,10) is its value at the centroid
    area, mean = surf.mean([1], field(mesh, lambda x, y, z: x + 2 * y + 3 * z))
    assert area == approx(50.0) and mean == approx(10.0)
    # and of x^2 it is a^2 / 6
    assert surf.mean([1], field(mesh, lambda x, y, z: x * x))[1] == approx(100.0 / 6)
    assert surf.mean([1, 3], field(mesh, lambda x, y, z: 7.0))[1] == approx(7.0)


def test_curved_faces_are_integrated_as_the_solver_sees_them():
    mesh = tet()
    tri = mesh.tris[0]  # Face1, in the plane z = 0
    for n in tri[3:]:  # bulge its mid-side nodes out of the plane
        x, y, _z = mesh.nodes[n]
        mesh.nodes[n] = (x, y, -0.8)
    got = sum(w for w, _n in heat.tri_points(mesh, tri))

    def point(xi, et):  # the quadratic triangle's surface, for a reference area from many small flat triangles
        n = heat._tri_shape(xi, et)[0]
        return tuple(sum(n[i] * mesh.nodes[tri[i]][k] for i in range(6)) for k in range(3))

    m, ref = 60, 0.0
    for i in range(m):
        for j in range(m - i):
            a, b, c = point(i / m, j / m), point((i + 1) / m, j / m), point(i / m, (j + 1) / m)
            ref += fem.norm(fem._cross(fem._sub(b, a), fem._sub(c, a))) / 2
            if i + j < m - 1:
                d = point((i + 1) / m, (j + 1) / m)
                ref += fem.norm(fem._cross(fem._sub(d, b), fem._sub(c, b))) / 2
    assert ref > 50.5  # clearly larger than the flat face
    assert got == approx(ref, rel=2e-3)  # the three-point rule CalculiX uses
    assert fem.tri_area_normal(mesh, tri)[0] == approx(50.0)  # the flat triangle through the corners misses it


def test_volume_shares_of_straight_and_curved_tetrahedra():
    mesh = tet()
    solid = heat.body(mesh)
    assert solid.volume == approx(1000.0 / 6)
    # a straight 10-node tetrahedron puts -1/20 of its volume on each corner and 1/5 on each mid-side node
    assert [solid.shares[n] for n in (1, 2, 3, 4)] == approx([-1000.0 / 120] * 4)
    assert [solid.shares[n] for n in (5, 6, 7, 8, 9, 10)] == approx([1000.0 / 30] * 6)
    # the integration-point rule gives the same for it
    assert heat._straight(mesh.nodes, mesh.tets[0])
    n, dxi, det, dze = heat._TET_POINTS[0]
    assert sum(n) == approx(1.0) and sum(dxi) == approx(0.0) and sum(det) == approx(0.0) and sum(dze) == approx(0.0)
    mid = mesh.tets[0][4]  # the mid-side node of edge 1-2, on the x axis
    x, y, z = mesh.nodes[mid]
    mesh.nodes[mid] = (x, y - 1.0, z - 1.0)  # bulge the edge outwards
    assert not heat._straight(mesh.nodes, mesh.tets[0])
    volume, shares = heat.tet_shares(mesh, mesh.tets[0])
    assert volume > 1000.0 / 6 + 5 and sum(shares) == approx(volume)
    assert heat.body(mesh).volume == approx(volume)
    # the mean temperature of the solid: T = x has its mean at the centroid, 2.5
    mesh = tet()
    nodes = mesh.used_nodes()
    assert heat.volume_mean(heat.body(mesh), nodes, [mesh.nodes[n][0] for n in nodes]) == approx(2.5)
    # heat taken up: rho c V dT = 2700 * 896 * 166.7e-9 m^3 * 10 K
    assert heat.stored_heat_j(ALU, heat.body(mesh), 30.0, 20.0) == approx(2700 * 896 * 1000e-9 / 6 * 10)
    assert heat.stored_heat_j(heat.ThermalMaterial("x", 1.0), heat.body(mesh), 30.0, 20.0) is None


# ----------------------------------------------------------------------
# solver input
# ----------------------------------------------------------------------

def everything():
    mesh = tet()
    cond = heat.Conditions([heat.FixedTemperature([1], 80.0)], [heat.Convection([3], 25.0, 20.0)],
                           [heat.HeatFlux([2], power=2.0), heat.HeatFlux([4], flux=5000.0)],
                           [heat.Radiation([3], 0.9, 30.0)], 1.5)
    return mesh, cond, heat.surface(mesh, cond.faces()), heat.element_faces(mesh), heat.body(mesh)


def test_steady_deck_and_its_units():
    mesh, cond, surf, elements, solid = everything()
    deck = heat.ccx_input(mesh, ALU, cond, surf, elements, solid.volume, 35.0)
    assert "*ELEMENT, TYPE=C3D10, ELSET=Eall\n1,1,2,3,4,5,6,7,8,10,9\n" in deck
    assert "*NSET, NSET=NT1\n1,2,3,5,6,7" in deck
    # W/(m K) is mW/(mm K); a steady state needs no heat capacity
    assert "*MATERIAL, NAME=MAT\n*CONDUCTIVITY\n167\n*SOLID SECTION, ELSET=Eall, MATERIAL=MAT\n" in deck
    assert "*SPECIFIC HEAT" not in deck and "*DENSITY" not in deck
    assert "*PHYSICAL CONSTANTS, ABSOLUTE ZERO=-273.15, STEFAN BOLTZMANN=5.67037442e-11\n" in deck
    assert "*INITIAL CONDITIONS, TYPE=TEMPERATURE\nNall,35\n*STEP\n*HEAT TRANSFER, STEADY STATE\n" in deck
    assert "*BOUNDARY\nNT1,11,11,80\n" in deck
    # 25 W/(m^2 K) is 0.025 mW/(mm^2 K), on face 3 of element 1 with the air at 20
    assert "*FILM\n1,F3,20,0.025\n" in deck
    assert "*RADIATE\n1,R3,30,0.9\n" in deck
    # 2 W on 50 mm^2 is 40 mW/mm^2; 5000 W/m^2 is 5 mW/mm^2; 1.5 W in 166.7 mm^3 is 9 mW/mm^3
    assert "*DFLUX\n1,S2,40\n1,S4,5\nEall,BF,9\n" in deck
    assert deck.endswith("*NODE FILE\nNT\n*NODE PRINT, NSET=NT1, TOTALS=ONLY\nRFL\n*END STEP\n")
    assert heat.flux_mw_mm2(heat.HeatFlux([2], power=-2.0), 50.0) == approx(-40.0)
    assert heat.STEFAN_BOLTZMANN_MM == approx(5.670374419e-11)
    # without radiation there are no physical constants, and without held faces no node print
    plain = heat.Conditions([], [heat.Convection([3], 25.0)], [heat.HeatFlux([2], power=2.0)])
    deck = heat.ccx_input(mesh, ALU, plain, heat.surface(mesh, plain.faces()), elements)
    assert "*PHYSICAL CONSTANTS" not in deck and "*NODE PRINT" not in deck and "*BOUNDARY" not in deck


def test_transient_deck():
    mesh, cond, surf, elements, solid = everything()
    deck = heat.ccx_input(mesh, ALU, cond, surf, elements, solid.volume, 20.0, (100.0, 20, 4), iterative=True)
    # J/(kg K) is 1e6 mJ/(t K), kg/m^3 is 1e-12 t/mm^3
    assert "*CONDUCTIVITY\n167\n*SPECIFIC HEAT\n896000000\n*DENSITY\n2.7e-09\n" in deck
    # 20 fixed increments of 5 s, written every fourth
    assert "*STEP, INC=30\n*HEAT TRANSFER, DIRECT, SOLVER=ITERATIVE SCALING\n5,100\n" in deck
    assert "*NODE FILE, FREQUENCY=4\nNT\n*NODE PRINT, NSET=NT1, TOTALS=ONLY, FREQUENCY=4\nRFL\n" in deck
    assert "*HEAT TRANSFER, DIRECT\n" in heat.ccx_input(mesh, ALU, cond, surf, elements, solid.volume, 20.0,
                                                        (100.0, 20, 4))


def test_deck_refuses_what_is_missing():
    mesh, cond, surf, elements, solid = everything()
    with pytest.raises(ToolError, match="needs a thermal conductivity"):
        heat.ccx_input(mesh, heat.ThermalMaterial("x", 0.0), cond, surf, elements, solid.volume)
    with pytest.raises(ToolError, match="specific heat and density"):
        heat.ccx_input(mesh, heat.ThermalMaterial("x", 5.0), cond, surf, elements, solid.volume, 20.0, (10.0, 20, 1))
    with pytest.raises(ToolError, match="needs a duration"):
        heat.ccx_input(mesh, ALU, cond, surf, elements, solid.volume, 20.0, (0.0, 20, 1))
    with pytest.raises(ToolError, match="no volume for the heat source"):
        heat.ccx_input(mesh, ALU, cond, surf, elements)
    bad = heat.Conditions([], [heat.Convection([3], 0.0)])
    with pytest.raises(ToolError, match="coefficient must be positive"):
        heat.ccx_input(mesh, ALU, bad, heat.surface(mesh, [3]), elements)
    bad = heat.Conditions([heat.FixedTemperature([1], 5)], radiation=[heat.Radiation([3], 1.5)])
    with pytest.raises(ToolError, match="emissivity must be above 0 and at most 1"):
        heat.ccx_input(mesh, ALU, bad, heat.surface(mesh, [1, 3]), elements)


def test_time_plan():
    # (reported steps, sampled times, solver increments, increments per sample)
    assert heat.time_plan(20, 5000) == (20, 20, 20, 1)
    assert heat.time_plan(5, 5000) == (5, 20, 20, 1)  # sampled more often than reported
    assert heat.time_plan(8, 5000) == (8, 24, 24, 1)
    assert heat.time_plan(50, 5000) == (50, 50, 50, 1)
    assert heat.time_plan(500, 5000) == (100, 100, 100, 1)  # at most MAX_STEPS
    assert heat.time_plan(1, 5000)[0] == 2
    # a large mesh: fewer samples fit the memory, the solver still takes 20 steps
    assert heat.time_plan(20, 200000) == (10, 10, 20, 2)
    assert heat.time_plan(4, 150000) == (4, 12, 24, 2)
    assert heat.time_plan(20, 2000000) == (5, 5, 20, 4)


def test_solver_errors_are_reworded_for_heat():
    with pytest.raises(fem.ProgramError) as info:
        fem.check_ccx_output("*ERROR in sgi: singular matrix")
    text = heat.solver_error(str(info.value), False)
    assert "nothing sets the temperature level" in text and "free to move" not in text
    with pytest.raises(fem.ProgramError) as info:
        fem.check_ccx_output("too many cutbacks\nbest solution and residuals are in the frd file")
    assert "radiation makes it nonlinear" in heat.solver_error(str(info.value), False)
    assert "use more steps" in heat.solver_error(str(info.value), True)
    assert heat.solver_error("CalculiX took longer than 300 s", True).endswith("or ask for fewer steps")
    assert heat.solver_error("CalculiX reported: *ERROR x", False) == "CalculiX reported: *ERROR x"


# ----------------------------------------------------------------------
# reading results
# ----------------------------------------------------------------------

FRD = """    1C
    2C                             3                                     1
 -1         1 0.00000E+00 0.00000E+00 0.00000E+00
 -1         2 1.00000E+01 0.00000E+00 0.00000E+00
 -1         3 0.00000E+00 1.00000E+01 0.00000E+00
 -3
    1PSTEP                         1           2           1
  100CL  101 80.64000000           3                     1    1           1
 -4  NDTEMP      1    1
 -5  T           1    1    0    0
 -1         1 7.55260E+01
 -1         2-1.25000E+01
 -1         3 1.00000E+02
 -3
    1PSTEP                         2           4           1
  100CL  102 161.2800000           3                     1    2           1
 -4  DISP        4    1
 -5  D1          1    2    1    0
 -1         1 9.00000E+00 9.00000E+00 9.00000E+00
 -3
 -4  NDTEMP      1    1
 -5  T           1    1    0    0
 -1         1 6.00000E+01
 -1         2-2.00000E+01
 -1         3 1.00000E+02
 -3
 9999
"""


def test_read_temperatures_of_every_reported_time():
    nodes, blocks = heat.read_temperatures(FRD.splitlines())
    assert nodes == [1, 2, 3]
    assert [t for t, _v in blocks] == approx([80.64, 161.28])
    assert list(blocks[0][1]) == approx([75.526, -12.5, 100.0])  # a negative value leaves no space before it
    assert list(blocks[1][1]) == approx([60.0, -20.0, 100.0])  # other result blocks are skipped
    assert heat.read_temperatures([]) == ([], [])
    with pytest.raises(ToolError, match="different sizes"):
        heat.read_temperatures((FRD.replace(" -1         2-2.00000E+01\n", "")).splitlines())


DAT = """
                        S T E P       1


                                INCREMENT     2


 total heat generation for set NT1 and time  0.2000000E-01

        3.618367E+05

 total heat generation for set NT2 and time  0.2000000E-01

       -1.500000E+02

                                INCREMENT     4

 total heat generation for set NT1 and time  0.4000000E-01

        2.500000E+05
"""


def test_read_heat_totals_per_set_and_time():
    totals = heat.read_heat_totals(DAT)
    assert totals == {"NT1": [(0.02, 361836.7), (0.04, 250000.0)], "NT2": [(0.02, -150.0)]}
    assert heat.read_heat_totals("") == {}


def test_blocks_at_the_wanted_times():
    blocks = [(0.5, "a"), (1.0, "b"), (1.5, "c"), (2.0, "d"), (2.0000000001, "extra")]
    assert heat.at_times(blocks, 2.0, 4) == [(0.5, "a"), (1.0, "b"), (1.5, "c"), (2.0, "d")]
    assert heat.at_times(blocks, 2.0, 2) == [(1.0, "b"), (2.0, "d")]
    with pytest.raises(ToolError, match=r"no result for 2 s \(it wrote 3 of the 4 time steps\).*stopped early"):
        heat.at_times(blocks[:3], 2.0, 4)


def test_two_time_step_sizes_are_extrapolated():
    # backward Euler for dT/dt = -T from 1 over one unit of time, with 4 and with 8 steps, against exp(-t)
    def euler(n, samples=4):
        dt, t, out = 1.0 / n, 1.0, []
        for k in range(1, n + 1):
            t /= 1.0 + dt
            if k % (n // samples) == 0:
                out.append((k * dt, array("d", [t, 2 * t])))
        return out

    coarse, fine = euler(4), euler(8)
    blocks, diffs = heat.extrapolate(coarse, fine, 1.0)
    exact = [math.exp(-t) for t, _v in blocks]
    errors = [abs(v[0] - e) for (_t, v), e in zip(blocks, exact)]
    assert max(abs(v[0] - e) for (_t, v), e in zip(fine, exact)) > 0.02  # first order: 6 % off at the end
    assert max(errors) < 0.004  # the extrapolation is ten times closer
    assert diffs == approx([abs(f[1][1] - c[1][1]) for c, f in zip(coarse, fine)])
    assert blocks[-1][1][1] == approx(2 * blocks[-1][1][0])
    with pytest.raises(ToolError, match="4 and 3 time steps"):
        heat.extrapolate(coarse, fine[:3], 1.0)
    with pytest.raises(ToolError, match="do not report the same times"):
        heat.extrapolate(coarse, [(t + 0.01, v) for t, v in fine], 1.0)


def test_time_step_check_names_where_the_steps_are_too_long():
    blocks = [(t, array("d", [20.0, 20.0 + 10 * t])) for t in (1.0, 2.0, 3.0, 4.0)]  # warms by 40 K
    info, warnings = heat.time_step_check(blocks, [0.5, 0.3, 0.2, 0.1], 20.0, 20)
    assert info == {"increments": [20, 40], "largest_difference_k": 0.5,
                    "method": "solved with 20 and with 40 time steps (backward Euler) and extrapolated from the two"}
    assert warnings == []  # all within 3 % of the change
    info, warnings = heat.time_step_check(blocks, [4.0, 2.0, 0.2, 0.1], 20.0, 20)
    assert len(warnings) == 1 and warnings[0].startswith("In the first 2 s the two time-step sizes differ by up to 4 K")
    assert "Later values are not affected" in warnings[0] and "note" not in info
    # before the first reported time: a note, not a warning
    info, warnings = heat.time_step_check(blocks, [4.0, 2.0, 0.2, 0.1], 20.0, 20, first_reported=4.0)
    assert warnings == [] and info["note"].startswith("In the first 2 s")
    info, warnings = heat.time_step_check(blocks, [4.0, 2.0, 2.0, 3.0], 20.0, 20)
    assert warnings[0].startswith("Over the whole duration") and "Use more steps or a shorter duration" in warnings[0]


# ----------------------------------------------------------------------
# heat flows and the balance
# ----------------------------------------------------------------------

def test_heat_flows_integrate_convection_and_radiation():
    mesh = tet()
    temps = field(mesh, lambda x, y, z: 50.0 + 2 * x + y)
    cond = heat.Conditions([], [heat.Convection([1], 100.0, 20.0)], [heat.HeatFlux([2], power=0.3)],
                           [heat.Radiation([4], 0.8, 20.0)], 0.1)
    surf = heat.surface(mesh, cond.faces())
    rows = heat.heat_flows(mesh, cond, surf, temps, {}, heat.body(mesh))
    film, rad, flux, source = rows
    # Face1 (z = 0): the mean of 50 + 2 x + y is 60, so h A (T - Tamb) = 100 * 50e-6 * 40 = 0.2 W leave
    assert film["kind"] == "convection" and film["faces"] == ["Face1"] and film["area_mm2"] == approx(50.0)
    assert film["mean_temperature_c"] == approx(60.0) and film["heat_flow_w"] == approx(-0.2)
    # Face4 (x = 0, the triangle y, z >= 0, y + z <= 10): T = 50 + y, radiating sigma e (T^4 - Tamb^4) per area.
    # The integral over the face is that of f(y) (10 - y) dy, summed here by the midpoint rule
    m = 2000
    total = sum(((50.0 + (i + 0.5) * 10 / m + 273.15) ** 4 - 293.15 ** 4) * (10 - (i + 0.5) * 10 / m)
                for i in range(m)) * 10 / m * 1e-6  # m^2 K^4
    assert rad["kind"] == "radiation" and rad["heat_flow_w"] == approx(-SIGMA * 0.8 * total, rel=1e-4)
    assert rad["mean_temperature_c"] == approx(50.0 + 10 / 3.0, abs=1e-3)
    # a heat flux and the heat source are what was given
    assert flux["heat_flow_w"] == approx(0.3) and flux["condition"] == "heat flux, 0.3 W in total"
    assert source == {"condition": "heat source, generated evenly in the solid", "kind": "heat_source",
                      "heat_flow_w": 0.1, "_flow_mw": 100.0}
    assert "per_face" not in film
    public = heat.public_rows(rows)
    assert all("_flow_mw" not in r for r in public) and public[0]["heat_flow_w"] == approx(-0.2)


def test_held_face_flow_takes_off_what_other_conditions_put_on_its_nodes():
    mesh = tet()
    temps = field(mesh, lambda x, y, z: 80.0)
    # Face1 is held; Face2 next to it (sharing the edge along x) gets 2 W. CalculiX's total for the held nodes
    # leaves out the part of the 2 W that lands on the shared nodes, so that part is taken off again
    cond = heat.Conditions([heat.FixedTemperature([1], 80.0)], [], [heat.HeatFlux([2], power=2.0)])
    surf = heat.surface(mesh, cond.faces())
    rows = heat.heat_flows(mesh, cond, surf, temps, {"NT1": -1500.0})
    held, flux = rows
    # a uniform flux on a 6-node triangle goes to its mid-side nodes only, a third each: one of the three
    # (node 5, between corners 1 and 2) lies on the held face
    assert held["kind"] == "temperature" and held["heat_flow_w"] == approx(-1.5 - 2.0 / 3, rel=1e-3)
    assert flux["heat_flow_w"] == approx(2.0)
    # the same for a heat source: each held node's share of the volume
    cond = heat.Conditions([heat.FixedTemperature([1], 80.0)], heat_source_w=6.0)
    solid = heat.body(mesh)
    rows = heat.heat_flows(mesh, cond, heat.surface(mesh, [1]), temps, {"NT1": -1000.0}, solid)
    on_held = sum(solid.shares[n] for n in mesh.face_nodes([1])) / solid.volume  # -3/20 + 3/5 = 0.45
    assert on_held == approx(0.45)
    assert rows[0]["heat_flow_w"] == approx(-1.0 - 6.0 * 0.45, rel=1e-3) and rows[1]["heat_flow_w"] == 6.0
    # two faces in one condition are also listed one by one
    cond = heat.Conditions([], [heat.Convection([1, 2], 100.0, 20.0)])
    rows = heat.heat_flows(mesh, cond, heat.surface(mesh, [1, 2]), temps, {})
    assert [r["face"] for r in rows[0]["per_face"]] == ["Face1", "Face2"]
    assert sum(r["heat_flow_w"] for r in rows[0]["per_face"]) == approx(rows[0]["heat_flow_w"], rel=1e-3)
    many = dict(rows[0], faces=["Face%d" % i for i in range(1, 31)])
    cut = heat.public_rows([many])[0]
    assert len(cut["faces"]) == 12 and cut["more_faces"] == 18 and "per_face" not in cut


def test_balance_of_heat_in_and_out():
    mesh = tet()
    cond = heat.Conditions([heat.FixedTemperature([1], 80.0)], [heat.Convection([3], 100.0, 20.0)])
    surf = heat.surface(mesh, cond.faces())
    temps = field(mesh, lambda x, y, z: 80.0)
    rows = [{"_flow_mw": 5000.0}, {"_flow_mw": -4990.0}, {"_flow_mw": 0.0}]
    bal = heat.balance(rows, cond, surf, temps)
    assert bal == {"heat_in_w": 5.0, "heat_out_w": 4.99, "net_heat_w": 0.01, "error_percent": 0.2, "balanced": True}
    bal = heat.balance([{"_flow_mw": 5000.0}, {"_flow_mw": -4000.0}], cond, surf, temps)
    assert bal["balanced"] is False and bal["error_percent"] == 20.0
    # nothing flows: balanced, and no division by zero
    assert heat.balance([{"_flow_mw": 0.0}], cond, surf, temps)["balanced"] is True
    # tiny flows are judged against what the six figures of the result file can hide
    small = heat.balance([{"_flow_mw": 1e-5}, {"_flow_mw": -2e-5}], cond, surf, temps)
    assert small["balanced"] is True and small["error_percent"] == 50.0


def test_extremes_and_summary_line():
    mesh = tet()
    temps = field(mesh, lambda x, y, z: 20.0 + 3 * x)
    ext = heat.extremes(mesh, temps, 5.0, 17.0)
    assert ext["max_c"] == 50.0 and ext["max_at"]["location_mm"] == [10.0, 0.0, 0.0]
    assert ext["min_c"] == 20.0 and "Face4" in ext["min_at"]["faces"]
    with pytest.raises(ToolError, match="no temperatures"):
        heat.extremes(mesh, {}, 5.0, 17.0)
    out = dict(ext, analysis="steady", mean_c=27.5,
               balance={"heat_in_w": 5.0, "heat_out_w": 5.0, "error_percent": 0.002})
    line = heat.summary_line("Sink", out)
    assert line.startswith("Sink in the steady state: 20 to 50 °C, coldest (at ")
    assert line.endswith("mean 27.5 °C; heat in 5 W, out 5 W (balance within 0.002 %).")
    out.update(analysis="transient", duration_s=60.0, initial_temperature_c=20.0,
               steady_state={"close": False, "rate_k_per_s": 0.25},
               until={"temperature_c": 45.0, "at": "probe 2", "reached": True, "time_s": 41.5})
    line = heat.summary_line("Sink", out)
    assert line.startswith("Sink after 60 s from 20 °C: 20 to 50 °C")
    assert line.endswith("heat in 5 W, out 5 W at the end; not steady yet (still changing by up to 0.25 K/s); "
                         "45 °C first reached at probe 2 after 41.5 s.")
    out.update(steady_state={"close": True}, until={"temperature_c": 90.0, "at": "anywhere (the hottest point "
                                                    "of the part)", "reached": False})
    assert heat.summary_line("Sink", out).endswith("close to the steady state; 90 °C not reached anywhere.")


# ----------------------------------------------------------------------
# probes and the time series
# ----------------------------------------------------------------------

def test_probes_interpolate_inside_the_mesh():
    mesh = tet()
    temps = field(mesh, lambda x, y, z: 5.0 + x * x + 2 * y * z - z)  # quadratic: the elements carry it exactly
    probes = heat.locate_probes(mesh, [(2.0, 3.0, 1.0), (0.0, 0.0, 10.0), (5.0, 5.0, 0.0)], 5.0)
    assert [p.value(temps) for p in probes] == approx([5 + 4 + 6 - 1, -5.0, 30.0])
    assert all(p.note is None and len(p.nodes) == 10 for p in probes)
    # just outside (rounding, or a curved face): the nearest node; further away: refused
    near = heat.locate_probes(mesh, [(10.3, 0.0, 0.0)], 5.0)[0]
    assert near.nodes == (2,) and near.value(temps) == approx(105.0) and "nearest mesh node, 0.3 mm away" in near.note
    with pytest.raises(ToolError, match=r"probes\[2\] at \[30, 0, 0\] is outside the part \(20 mm from it\)"):
        heat.locate_probes(mesh, [(1.0, 1.0, 1.0), (30.0, 0.0, 0.0)], 5.0)


def test_series_and_the_time_a_temperature_is_reached():
    mesh = tet()
    nodes = mesh.used_nodes()
    probes = heat.locate_probes(mesh, [(10.0, 0.0, 0.0), (0.0, 0.0, 0.0)], 5.0)
    # warming from 20: the corner at x = 10 leads, T = 20 + t (1 + x / 10)
    blocks = [(t, array("d", [20.0 + t * (1 + mesh.nodes[n][0] / 10) for n in nodes])) for t in (10.0, 20.0, 30.0)]
    rows = heat.series(nodes, blocks, 20.0, probes)
    assert rows[0] == {"time_s": 0.0, "min_c": 20.0, "max_c": 20.0, "probes_c": [20.0, 20.0]}
    assert rows[2] == {"time_s": 20.0, "min_c": 40.0, "max_c": 60.0, "probes_c": [60.0, 40.0]}
    assert "probes_c" not in heat.series(nodes, blocks, 20.0, [])[1]
    cond = heat.Conditions(heat_flux=[heat.HeatFlux([1], power=1.0)])
    # anywhere: the hottest point reaches 50 after 15 s; at probe 2 (the cold corner) only after 30 s
    hit = heat.until(rows, 50.0, None, cond)
    assert hit == {"temperature_c": 50.0, "at": "anywhere (the hottest point of the part)", "reached": True,
                   "time_s": 15.0}
    assert heat.until(rows, 50.0, 2, cond) == {"temperature_c": 50.0, "at": "probe 2", "reached": True, "time_s": 30.0}
    miss = heat.until(rows, 95.0, 1, cond)
    assert miss["reached"] is False and miss["note"] == "not reached within 30 s: 80 °C at the end"
    # a target below the start is watched at the coldest point
    assert heat.until(rows, 10.0, None, cond)["at"].startswith("anywhere (the coldest point")
    # a face held beyond the target is there from the first moment: say so instead of '0 s'
    held = heat.Conditions([heat.FixedTemperature([1], 100.0)])
    jump = heat.until(rows, 50.0, None, held)
    assert jump["time_s"] == 0.0 and "held at 100 °C is there from the start; give until_probe" in jump["note"]
    assert heat.until(rows, 50.0, 1, held)["time_s"] == 15.0
    assert heat.first_crossing([0, 1, 2], [5.0, 3.0, 1.0], 2.0) == approx(1.5)  # falling
    assert heat.first_crossing([0, 1], [5.0, 5.0], 5.0) == 0 and heat.first_crossing([0, 1], [1.0, 2.0], 5.0) is None
    assert heat.first_crossing([], [], 5.0) is None


def test_steady_state_is_judged_by_the_rate_at_the_end():
    def run(taus):  # an exponential approach from 20 to 100, followed for ``taus`` time constants
        times = [taus * k / 20.0 for k in range(1, 21)]
        return [(t, array("d", [100.0 - 80.0 * math.exp(-t), 100.0])) for t in times], taus

    blocks, duration = run(2.0)
    early = heat.steady_state(blocks, 20.0, duration)
    assert early["close"] is False and "not a steady state yet" in early["note"] and early["rate_k_per_s"] > 5
    blocks, duration = run(8.0)
    late = heat.steady_state(blocks, 20.0, duration)
    assert late["close"] is True and "close to the steady state" in late["note"]
    assert late["largest_change_since_start_k"] == approx(80.0, abs=0.1)
    # nothing changed at all, or a single block
    still = [(1.0, array("d", [20.0, 20.0]))]
    assert heat.steady_state(still, 20.0, 1.0)["close"] is True


# ----------------------------------------------------------------------
# the tools: material, inputs, registry
# ----------------------------------------------------------------------

def test_thermal_properties_come_from_the_material_library():
    """The values are the library's (tests/test_material_library.py). Most materials have both; where the
    library's sources give none, the tool asks for the value."""
    known = [m for m in mat.MATERIALS if m.thermal_conductivity_w_m_k and m.specific_heat_j_kg_k]
    assert len(known) > 0.8 * len(mat.MATERIALS)
    for m in known:
        props = m.properties()
        assert props["thermal_conductivity_w_m_k"] == m.thermal_conductivity_w_m_k
        assert props["specific_heat_j_kg_k"] == m.specific_heat_j_kg_k
        # a diffusivity between wood's (0.1 mm^2/s) and copper's (115 mm^2/s)
        tm = heat.ThermalMaterial(m.name, m.thermal_conductivity_w_m_k, m.specific_heat_j_kg_k, m.density)
        assert 0.05 < tm.diffusivity_mm2_s() < 130, m.key
    assert heat.ThermalMaterial("x", 1.0).diffusivity_mm2_s() is None
    copper = heat.ThermalMaterial("Cu", 391.0, 385.0, 8890.0)
    assert copper.diffusivity_mm2_s() == approx(114.2, rel=0.01)

    # a material the library has no conductivity for: asked for, and taken when given
    mdf = mat.BY_KEY["mdf"]
    assert mdf.thermal_conductivity_w_m_k is None
    with pytest.raises(ToolError, match="has no thermal conductivity.*Pass conductivity_w_m_k"):
        heat_tools.thermal_material(None, FakeObj(), {"material": "MDF"}, False)
    m, _ = heat_tools.thermal_material(None, FakeObj(), {"material": "MDF", "conductivity_w_m_k": 0.13}, False)
    assert (m.name, m.conductivity_w_m_k) == (mdf.name, 0.13)
    # one with a conductivity and no specific heat: enough for the steady state, asked for over time
    plate = mat.BY_KEY["al-mic6"]
    assert plate.thermal_conductivity_w_m_k and plate.specific_heat_j_kg_k is None
    m, _ = heat_tools.thermal_material(None, FakeObj(), {"material": plate.name}, False)
    assert m.conductivity_w_m_k == plate.thermal_conductivity_w_m_k
    with pytest.raises(ToolError, match="needs the specific heat.*pass specific_heat_j_kg_k"):
        heat_tools.thermal_material(None, FakeObj(), {"material": plate.name}, True)


def test_material_from_the_table_and_overrides():
    obj = FakeObj(material=("Aluminium 6061-T6", 2700.0))
    m, info = heat_tools.thermal_material(None, obj, {}, False)
    assert (m.name, m.conductivity_w_m_k, m.specific_heat_j_kg_k, m.density_kg_m3) == ("Aluminium 6061-T6", 167.0,
                                                                                      896.0, 2700.0)
    assert info == {"name": "Aluminium 6061-T6", "source": "assigned", "conductivity_w_m_k": 167.0}
    m, info = heat_tools.thermal_material(None, obj, {"material": "304"}, True)
    assert info == {"name": "Stainless steel 304", "source": "given", "conductivity_w_m_k": 16.2,
                    "specific_heat_j_kg_k": 500.0, "density_kg_m3": 8000.0}
    m, _ = heat_tools.thermal_material(None, obj, {"conductivity_w_m_k": 120, "specific_heat_j_kg_k": 880,
                                                   "density_kg_m3": 2650}, True)
    assert (m.conductivity_w_m_k, m.specific_heat_j_kg_k, m.density_kg_m3) == (120.0, 880.0, 2650.0)
    # plastics and wood come with what their values stand for
    _, info = heat_tools.thermal_material(None, FakeObj(), {"material": "PETG"}, False)
    assert info["conductivity_w_m_k"] == 0.21 and "3D-printed part with infill conducts less" in info["notes"][0]
    _, info = heat_tools.thermal_material(None, FakeObj(), {"material": "oak"}, False)
    assert any("across it" in n for n in info["notes"])
    # a custom material by its properties only
    m, info = heat_tools.thermal_material(None, FakeObj(), {"conductivity_w_m_k": 1.4}, False)
    assert m.name == "Custom" and m.specific_heat_j_kg_k is None and info["source"] == "given"


def test_material_errors_say_what_to_pass():
    with pytest.raises(ToolError, match="has no material. Assign one with set_material.*conductivity_w_m_k"):
        heat_tools.thermal_material(None, FakeObj(), {}, False)
    with pytest.raises(ToolError, match=r"with specific_heat_j_kg_k and density_kg_m3"):
        heat_tools.thermal_material(None, FakeObj(), {}, True)
    mystery = FakeObj(material=("Mystery", 1500.0))
    with pytest.raises(ToolError, match="Mystery has no thermal conductivity.*Pass conductivity_w_m_k"):
        heat_tools.thermal_material(None, mystery, {}, False)
    with pytest.raises(ToolError, match="needs the specific heat of Mystery: pass specific_heat_j_kg_k"):
        heat_tools.thermal_material(None, mystery, {"conductivity_w_m_k": 2}, True)
    with pytest.raises(ToolError, match="needs the density of Custom"):
        heat_tools.thermal_material(None, FakeObj(), {"conductivity_w_m_k": 2, "specific_heat_j_kg_k": 900}, True)


def test_conditions_are_parsed_from_the_arguments():
    cond, insulated = heat_tools.parse_conditions({
        "temperatures": [{"faces": ["Face1"], "temperature": 80}],
        "convection": [{"faces": ["others"], "coefficient": 8}, {"faces": ["face3", 4], "coefficient": 50, "ambient": 30}],
        "heat_flux": [{"faces": ["Face2"], "power": 5}],
        "radiation": [{"faces": ["Others"], "emissivity": 0.9, "ambient": 15}],
        "insulated_faces": ["Face6"], "heat_source": 2.5}, 8)
    assert insulated == [6] and cond.heat_source_w == 2.5
    assert cond.temperatures[0].faces == [1] and cond.temperatures[0].temperature == 80.0
    # 'others': not held, no heat flux, not insulated, and not in another entry of the same kind
    assert cond.convection[0].faces == [5, 7, 8] and cond.convection[0].ambient == heat.DEFAULT_AMBIENT
    assert cond.convection[1].faces == [3, 4] and cond.convection[1].ambient == 30.0
    assert cond.radiation[0].faces == [3, 4, 5, 7, 8] and cond.radiation[0].ambient == 15.0
    assert cond.heat_flux[0].power == 5.0 and cond.heat_flux[0].flux is None
    heat.check_conditions(cond, False)

    def bad(match, **a):
        with pytest.raises(ToolError, match=match):
            heat_tools.parse_conditions(a, 6)

    bad("Face9 does not exist; the part has Face1 to Face6", temperatures=[{"faces": ["Face9"], "temperature": 1}])
    bad("expected face names like Face1", convection=[{"faces": ["top"], "coefficient": 5}])
    bad(r"temperatures\[1\]: 'others' is for convection and radiation",
        temperatures=[{"faces": ["others"], "temperature": 1}])
    bad(r"convection\[1\]: give either face names or \['others'\]", convection=[{"faces": ["others", "Face1"],
                                                                               "coefficient": 5}])
    bad("convection: only one entry can take", convection=[{"faces": ["others"], "coefficient": 5}] * 2)
    bad("no faces are left", temperatures=[{"faces": [1, 2, 3, 4, 5, 6], "temperature": 1}],
        convection=[{"faces": ["others"], "coefficient": 5}])
    bad(r"heat_flux\[1\] needs either power", heat_flux=[{"faces": ["Face1"]}])
    bad(r"heat_flux\[1\] needs either power", heat_flux=[{"faces": ["Face1"], "power": 1, "flux": 2}])
    bad(r"convection\[1\] needs a coefficient above 0.*5-10 for still air", convection=[{"faces": ["Face1"]}])
    bad(r"radiation\[1\] needs an emissivity above 0 and at most 1", radiation=[{"faces": ["Face1"],
                                                                               "emissivity": 1.2}])
    bad("below absolute zero", temperatures=[{"faces": ["Face1"], "temperature": -300}])
    bad("Face2 also has a thermal condition", convection=[{"faces": ["Face2"], "coefficient": 5}],
        insulated_faces=["Face2"])


def test_registry_entries():
    reg = build_registry()
    tool = reg.get("analyze_heat")
    assert tool.mutates and not tool.risky and not tool.requires_gui
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["object"]
    assert props["analysis"]["enum"] == ["steady", "transient"] and props["analysis"]["default"] == "steady"
    assert set(props["convection"]["items"]["properties"]) == {"faces", "coefficient", "ambient"}
    assert props["convection"]["items"]["required"] == ["faces", "coefficient"]
    assert set(props["heat_flux"]["items"]["properties"]) == {"faces", "power", "flux"}
    assert set(props["radiation"]["items"]["properties"]) == {"faces", "emissivity", "ambient"}
    assert props["mesh"]["default"] == "medium" and props["plot"]["default"] == "temperature"
    assert {"temperatures", "heat_source", "duration", "initial_temperature", "steps", "probes", "until_temperature",
            "until_probe", "material", "conductivity_w_m_k", "specific_heat_j_kg_k", "density_kg_m3",
            "insulated_faces", "view"} <= set(props)
    # the description gives the coefficients a model needs to pick one
    assert "5-10 for still air" in tool.description and "500-10000 for water" in tool.description
    assert "insulated" in tool.description
    assert not reg.get("heat_results").mutates

    from openfillet.agent.toolsets import GROUPS, ON_REQUEST, group_of

    assert group_of("analyze_heat") == group_of("heat_results") == "thermal"
    assert "heat transfer" in GROUPS["thermal"][0] and "thermal" in ON_REQUEST


def test_heat_results_without_an_analysis():
    with pytest.raises(ToolError, match="no heat analysis yet; run analyze_heat"):
        heat_tools.stored_result(None, FakeObj())
    with pytest.raises(ToolError, match="cannot be read; run analyze_heat again"):
        obj = FakeObj(props=["CopilotHeat"])
        obj.CopilotHeat = "{not json"
        heat_tools.stored_result(None, obj)


def test_refusals_before_the_solver_is_needed(box):
    ctx, obj = box(20.0, 50.0, 50.0)
    held = [{"faces": ["Face1"], "temperature": 100}]
    base = {"object": "Beam", "material": "S235"}

    def bad(match, **a):
        with pytest.raises(ToolError, match=match):
            heat_tools.analyze(ctx, dict(base, **a))

    bad("no thermal conditions")
    bad("nothing takes the heat away", heat_flux=[{"faces": ["Face1"], "power": 3}])
    bad("duration belongs to analysis='transient'", temperatures=held, duration=5)
    bad("until_temperature belongs to analysis='transient'", temperatures=held, until_temperature=50)
    bad("steps belongs to analysis='transient'", temperatures=held, steps=5)
    bad("needs duration: how many seconds", temperatures=held, analysis="transient")
    bad("until_probe 1: give probes", temperatures=held, analysis="transient", duration=5, until_probe=1,
        until_temperature=50)
    bad("until_probe goes with until_temperature", temperatures=held, analysis="transient", duration=5,
        probes=[[1, 1, 1]], until_probe=1)
    bad("at most 20 probes", temperatures=held, probes=[[1, 1, 1]] * 21)
    with pytest.raises(ToolError, match="Beam has no material"):
        heat_tools.analyze(ctx, {"object": "Beam", "temperatures": held})
    ctx2, _ = box(solids=2)
    with pytest.raises(ToolError, match="separate solids"):
        heat_tools.analyze(ctx2, dict(base, temperatures=held))


def test_no_solver_fails_with_install_instructions(box, monkeypatch):
    ctx, _ = box()
    monkeypatch.setattr(fem, "find_program", lambda program, *a, **k: None if program == "ccx" else "/usr/bin/gmsh")
    with pytest.raises(ToolError, match="CalculiX \\(ccx\\).*was not found.*conda install -c conda-forge calculix"):
        heat_tools.analyze(ctx, {"object": "Beam", "material": "S235",
                                 "temperatures": [{"faces": ["Face1"], "temperature": 100}]})


# ----------------------------------------------------------------------
# end to end with the real Gmsh and CalculiX
# ----------------------------------------------------------------------

@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_wall_matches_the_series_resistance(box):
    ctx, obj = box(20.0, 50.0, 50.0)
    out = heat_tools.analyze(ctx, {"object": "Beam", "material": "S235", "mesh": "coarse",
                                   "temperatures": [{"faces": ["Face1"], "temperature": 100}],
                                   "convection": [{"faces": ["Face2"], "coefficient": 500, "ambient": 20}],
                                   "probes": [[10, 25, 25]]})
    r = out.data
    # Q = (T1 - Tamb) / (L / (k A) + 1 / (h A)) = 84 W; the cooled face is at Tamb + Q / (h A) = 87.3
    q = 80 / (0.02 / (K_S235 * 2.5e-3) + 1 / (500 * 2.5e-3))
    assert r["min_c"] == approx(20 + q / 1.25, abs=0.01) and r["max_c"] == approx(100.0)
    assert [row["heat_flow_w"] for row in r["heat_flows"]] == approx([q, -q], rel=1e-3)
    assert r["balance"]["error_percent"] < 0.01 and "balanced" not in r["balance"]
    assert r["probes"][0]["temperature_c"] == approx((100 + r["min_c"]) / 2, abs=0.01)  # half-way through
    assert r["summary"].startswith("Beam in the steady state: %g" % r["min_c"]) and len(out.images) == 1
    assert r["mesh"]["element_type"].startswith("10-node") and r["time_s"]["total"] > 0
    # stored on the object, and read back
    assert obj.status["CopilotHeat"] == ["Hidden"]
    back = heat_tools.stored_result(ctx, obj)
    assert back["stale"] is False and back["heat_flows"] == r["heat_flows"] and "analysed_at" in back
    obj.Shape.Volume += 1  # the part changed
    assert heat_tools.stored_result(ctx, obj)["stale"] is True


@pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")
def test_block_cools_like_a_lumped_mass(box):
    ctx, obj = box(10.0, 10.0, 10.0)
    tau = 2700.0 * 896.0 * 1e-6 / (20.0 * 6e-4)  # rho c V / (h A) = 201.6 s
    out = heat_tools.analyze(ctx, {"object": "Beam", "material": "6061", "mesh": "coarse", "plot": "none",
                                   "analysis": "transient", "duration": tau, "initial_temperature": 100, "steps": 4,
                                   "convection": [{"faces": ["others"], "coefficient": 20}], "until_temperature": 60})
    r = out.data
    for row in r["series"]:
        assert row["max_c"] == approx(20 + 80 * math.exp(-row["time_s"] / tau), abs=0.1)
    assert len(r["series"]) == 5 and r["until"]["time_s"] == approx(tau * math.log(2), rel=0.005)
    assert r["steady_state"]["close"] is False and not out.images
