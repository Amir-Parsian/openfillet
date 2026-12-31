"""Heat transfer analysis (analyze_heat, heat_results) on real FreeCAD parts, against textbook formulas.

Needs Gmsh and CalculiX (ccx), like the stress analysis tests; without them only the tests that stop
before the solver run. Each test states the formula its numbers come from."""

import json
import math
import os

import pytest
from pytest import approx

from openfillet.tools import fem_tools, heat_tools
from openfillet.tools import materials as mat

S235 = mat.BY_KEY["steel-s235"]  # the tests' steel, as the material library has it
K_S235, C_S235 = S235.thermal_conductivity_w_m_k, S235.specific_heat_j_kg_k  # W/(m K), J/(kg K)


def _have_solver():
    import FreeCAD

    try:
        fem_tools.find_programs(FreeCAD)
        return True
    except Exception:
        return False


HAVE_SOLVER = _have_solver()
if not HAVE_SOLVER and os.environ.get("OPENFILLET_REQUIRE_FEM"):  # CI installs them: never skip there
    raise RuntimeError("OPENFILLET_REQUIRE_FEM is set but gmsh or ccx was not found")
needs_solver = pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")

SIGMA = 5.670374419e-8  # W/(m^2 K^4)


def part(doc, name, shape):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj


def plane_at(obj, axis, value):
    """The planar face whose centre lies at ``value`` on ``axis`` ('x', 'y' or 'z')."""
    found = ["Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces) if type(f.Surface).__name__ == "Plane"
             and abs(getattr(f.CenterOfMass, axis) - value) < 1e-6 and f.Area > 1e-3]
    assert len(found) == 1, found
    return found[0]


def analyze(run, **args):
    res = run.raw("analyze_heat", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def refused(run, **args):
    res = run.raw("analyze_heat", **args)
    assert res.is_error, res.text
    return res.text


def flow(r, kind, k=0):
    return [row for row in r["heat_flows"] if row["kind"] == kind][k]


def wall(doc, name="Wall"):
    """A 20 mm thick wall, 50 x 50 mm: Face1 at x = 0, Face2 at x = 20."""
    import Part

    obj = part(doc, name, Part.makeBox(20, 50, 50))
    assert plane_at(obj, "x", 0) == "Face1" and plane_at(obj, "x", 20) == "Face2"
    return obj


@needs_solver
def test_plane_wall_with_a_held_face_and_convection_matches_the_series_resistance(run, doc):
    wall(doc)
    run("set_material", objects=["Wall"], material="S235")
    before = [o.Name for o in doc.Objects]
    r, images = analyze(run, object="Wall", mesh="coarse", temperatures=[{"faces": ["Face1"], "temperature": 100}],
                        convection=[{"faces": ["Face2"], "coefficient": 500, "ambient": 20}])
    # conduction and convection in series: Q = (T1 - Tamb) / (L / (k A) + 1 / (h A))
    k, h, area, length = K_S235, 500.0, 2.5e-3, 0.02
    q = (100 - 20) / (length / (k * area) + 1 / (h * area))  # 84.13 W
    surface = 20 + q / (h * area)  # 87.30 degrees C
    assert r["analysis"] == "steady"
    assert r["min_c"] == approx(surface, abs=0.01) and r["max_c"] == approx(100)
    assert "Face2" in r["min_at"]["faces"] and "Face1" in r["max_at"]["faces"]
    assert r["mean_c"] == approx((100 + surface) / 2, abs=0.01)  # a linear profile
    held, film = flow(r, "temperature"), flow(r, "convection")
    assert held["faces"] == ["Face1"] and held["heat_flow_w"] == approx(q, rel=1e-3)  # in through the hot face
    assert film["faces"] == ["Face2"] and film["heat_flow_w"] == approx(-q, rel=1e-3)  # out to the air
    assert film["mean_temperature_c"] == approx(surface, abs=0.01) and film["area_mm2"] == approx(2500)
    assert r["balance"]["heat_in_w"] == approx(q, rel=1e-3) and r["balance"]["heat_out_w"] == approx(q, rel=1e-3)
    assert r["balance"]["error_percent"] < 0.01
    assert r["insulated"].startswith("4 of the 6 faces have no condition and are insulated")
    assert r["material"] == {"name": "Structural steel S235", "source": "assigned", "conductivity_w_m_k": K_S235}
    assert r["conditions"] == ["Face1: held at 100 °C", "Face2: convection, 500 W/(m²·K) to 20 °C"]
    assert "warnings" not in r
    assert "%g" % r["min_c"] in r["summary"] and "steady state" in r["summary"]
    assert len(images) == 1 and r["plot"].startswith("temperature plot")
    # nothing was added to the document; the result is a hidden property, kept for heat_results
    assert [o.Name for o in doc.Objects] == before
    obj = doc.getObject("Wall")
    assert "CopilotHeat" in obj.PropertiesList and "Hidden" in obj.getPropertyStatus("CopilotHeat")
    back = run("heat_results", object="Wall")
    assert back["stale"] is False and back["max_c"] == r["max_c"] and back["heat_flows"] == r["heat_flows"]
    assert "time_s" not in back and "plot" not in back
    # a changed part makes the stored result stale
    import Part

    obj.Shape = Part.makeBox(20, 50, 60)
    doc.recompute()
    back = run("heat_results", object="Wall")
    assert back["stale"] is True and "run analyze_heat again" in back["note"]


@needs_solver
def test_wall_with_a_heat_flux_and_convection(run, doc):
    wall(doc)
    # 10 W into Face1, taken off Face2 by air: T2 = Tamb + Q / (h A), T1 = T2 + Q L / (k A)
    k, h, area, length, q = 167.0, 50.0, 2.5e-3, 0.02, 10.0
    cold = 25 + q / (h * area)  # 105 degrees C
    hot = cold + q * length / (k * area)  # 105.479
    for flux in ({"power": 10}, {"flux": 4000}):  # 4000 W/m^2 on 25 cm^2 is the same 10 W
        r, _ = analyze(run, object="Wall", material="aluminium 6061", mesh="coarse", plot="none",
                       heat_flux=[dict(flux, faces=["Face1"])],
                       convection=[{"faces": ["Face2"], "coefficient": 50, "ambient": 25}])
        assert r["min_c"] == approx(cold, abs=0.01) and r["max_c"] == approx(hot, abs=0.01)
        assert flow(r, "heat_flux")["heat_flow_w"] == approx(q) and flow(r, "convection")["heat_flow_w"] == approx(-q)
        assert flow(r, "heat_flux")["mean_temperature_c"] == approx(hot, abs=0.01)
        assert r["balance"]["error_percent"] < 0.01 and r["balance"]["net_heat_w"] == approx(0, abs=1e-3)
        assert r["material"]["name"] == "Aluminium 6061-T6" and r["material"]["source"] == "given"
        assert "plot" not in r
    assert r["conditions"] == ["Face2: convection, 50 W/(m²·K) to 25 °C", "Face1: heat flux, 4000 W/m²"]
    # heat taken out through a face (a negative power) with a held face to supply it
    r, _ = analyze(run, object="Wall", material="aluminium 6061", mesh="coarse", plot="none",
                   heat_flux=[{"faces": ["Face1"], "power": -10}],
                   temperatures=[{"faces": ["Face2"], "temperature": 50}])
    assert r["min_c"] == approx(50 - q * length / (k * area), abs=0.01) and "Face1" in r["min_at"]["faces"]
    assert flow(r, "temperature")["heat_flow_w"] == approx(10, rel=1e-4)


@needs_solver
def test_heat_generated_in_a_slab_gives_the_parabolic_profile(run, doc):
    wall(doc)
    # 50 W generated evenly in a slab whose two faces are held at 20: T(x) = T0 + q x (L - x) / (2 k),
    # q = P / V the power per volume; the middle is q L^2 / (8 k) warmer, and each face takes half the heat
    k, length, power = 16.2, 0.02, 50.0
    q = power / (0.02 * 0.05 * 0.05)  # 1e6 W/m^3
    rise = q * length ** 2 / (8 * k)  # 3.086 K
    r, _ = analyze(run, object="Wall", material="304", mesh="medium", plot="none", heat_source=power,
                   temperatures=[{"faces": ["Face1", "Face2"], "temperature": 20}],
                   probes=[[10, 25, 25], [5, 10, 40], [15, 30, 12]])
    assert r["max_c"] == approx(20 + rise, abs=0.01) and r["min_c"] == approx(20)
    assert r["max_at"]["location_mm"][0] == approx(10, abs=0.5)  # in the middle plane
    assert [p["temperature_c"] for p in r["probes"]] == approx(
        [20 + rise, 20 + q * 0.005 * 0.015 / (2 * k), 20 + q * 0.015 * 0.005 / (2 * k)], abs=0.01)
    assert r["mean_c"] == approx(20 + rise * 2 / 3, abs=0.01)  # the mean of a parabola
    held = flow(r, "temperature")
    assert held["faces"] == ["Face1", "Face2"] and held["heat_flow_w"] == approx(-power, rel=1e-4)
    assert flow(r, "heat_source")["heat_flow_w"] == power
    assert r["balance"]["heat_in_w"] == approx(50) and r["balance"]["error_percent"] < 0.01
    assert r["conditions"][-1] == "heat source, 50 W generated evenly in the solid"
    assert r["material"]["conductivity_w_m_k"] == 16.2


@needs_solver
def test_pin_fin_matches_the_fin_equation(run, doc):
    import Part

    fin = part(doc, "Fin", Part.makeCylinder(2.5, 50))
    base, tip = plane_at(fin, "z", 0), plane_at(fin, "z", 50)
    side = ["Face%d" % (i + 1) for i, f in enumerate(fin.Shape.Faces) if type(f.Surface).__name__ == "Cylinder"]
    # a pin of diameter D with its base held and its side in air, tip insulated (Incropera, table 3.4, case B):
    # m = sqrt(4 h / (k D)), Q = sqrt(h P k A) (Tb - Tamb) tanh(m L), T(tip) = Tamb + (Tb - Tamb) / cosh(m L)
    k, h, d, length = 167.0, 50.0, 0.005, 0.05
    m = math.sqrt(4 * h / (k * d))
    q = math.sqrt(h * math.pi * d * k * math.pi * d ** 2 / 4) * 80 * math.tanh(m * length)  # 2.635 W
    t_tip = 20 + 80 / math.cosh(m * length)  # 80.85 degrees C
    r, _ = analyze(run, object="Fin", material="aluminium 6061", mesh="medium", plot="none",
                   temperatures=[{"faces": [base], "temperature": 100}],
                   convection=[{"faces": side, "coefficient": h, "ambient": 20}])
    assert flow(r, "convection")["area_mm2"] == approx(math.pi * 5 * 50, rel=2e-4)  # the curved face, as meshed
    assert flow(r, "temperature")["heat_flow_w"] == approx(q, rel=0.005)
    assert flow(r, "convection")["heat_flow_w"] == approx(-q, rel=0.005)
    assert r["min_c"] == approx(t_tip, abs=0.1) and tip in r["min_at"]["faces"]
    assert r["balance"]["error_percent"] < 0.01
    assert r["insulated"].startswith("1 of the 3 faces have no condition and are insulated")
    # with the tip in the air too (['others']: every face without a condition), a little more heat leaves:
    # Q = M (sinh mL + (h / (m k)) cosh mL) / (cosh mL + (h / (m k)) sinh mL)  (case A)
    r2, _ = analyze(run, object="Fin", material="aluminium 6061", mesh="medium", plot="none",
                    temperatures=[{"faces": [base], "temperature": 100}],
                    convection=[{"faces": ["others"], "coefficient": h, "ambient": 20}])
    big_m = math.sqrt(h * math.pi * d * k * math.pi * d ** 2 / 4) * 80
    ml, c = m * length, h / (m * k)
    q2 = big_m * (math.sinh(ml) + c * math.cosh(ml)) / (math.cosh(ml) + c * math.sinh(ml))
    assert sorted(flow(r2, "convection")["faces"]) == sorted(side + [tip])
    assert flow(r2, "temperature")["heat_flow_w"] == approx(q2, rel=0.005) and q2 > q
    assert r2["insulated"] == "every face has a condition; none is insulated"


@needs_solver
def test_radiating_face_balances_the_heat_put_in(run, doc):
    wall(doc)
    # 5 W into Face1 leaves Face2 by radiation only: P = sigma e A (T^4 - Tamb^4) gives the face's temperature
    k, e, area, length, power = K_S235, 0.8, 2.5e-3, 0.02, 5.0
    t_face = (power / (SIGMA * e * area) + 293.15 ** 4) ** 0.25 - 273.15  # 203.2 degrees C
    r, _ = analyze(run, object="Wall", material="S235", mesh="coarse", plot="none",
                   heat_flux=[{"faces": ["Face1"], "power": power}],
                   radiation=[{"faces": ["Face2"], "emissivity": e, "ambient": 20}])
    rad = flow(r, "radiation")
    assert rad["mean_temperature_c"] == approx(t_face, abs=0.05) and r["min_c"] == approx(t_face, abs=0.05)
    assert rad["heat_flow_w"] == approx(-power, rel=1e-3)
    assert rad["heat_flow_w"] == approx(-SIGMA * e * area * ((rad["mean_temperature_c"] + 273.15) ** 4 - 293.15 ** 4),
                                        rel=1e-3)
    assert r["max_c"] == approx(t_face + power * length / (k * area), abs=0.05)
    assert r["balance"]["error_percent"] < 0.1
    assert r["conditions"][1] == "Face2: radiation, emissivity 0.8 to 20 °C"
    # a held hot face radiating through the wall: conduction k A (T1 - Ts) / L = radiation at Ts
    r, _ = analyze(run, object="Wall", material="S235", mesh="coarse", plot="none",
                   temperatures=[{"faces": ["Face1"], "temperature": 600}],
                   radiation=[{"faces": ["Face2"], "emissivity": 1.0, "ambient": 20}])
    lo, hi = 20.0, 600.0
    for _ in range(60):  # solve k (600 - Ts) / L = sigma (Ts^4 - Tamb^4) for Ts by bisection
        mid = (lo + hi) / 2
        if k * (600 - mid) / length > SIGMA * ((mid + 273.15) ** 4 - 293.15 ** 4):
            lo = mid
        else:
            hi = mid
    assert flow(r, "radiation")["mean_temperature_c"] == approx(lo, abs=0.05)
    assert flow(r, "temperature")["heat_flow_w"] == approx(k * area * (600 - lo) / length, rel=1e-3)
    assert r["balance"]["error_percent"] < 0.1


@needs_solver
def test_small_block_cools_like_a_lumped_mass(run, doc):
    import Part

    part(doc, "Cube", Part.makeBox(10, 10, 10))
    run("set_material", objects=["Cube"], material="6061")
    # Biot number h L / k = 20 * 0.00167 / 167 = 2e-4: the block has one temperature (lumped capacitance),
    # T(t) = Tamb + (T0 - Tamb) exp(-t / tau) with tau = rho c V / (h A)
    rho, c, h, volume, area = 2700.0, 896.0, 20.0, 1e-6, 6e-4
    tau = rho * c * volume / (h * area)  # 201.6 s
    duration = 2 * tau
    r, images = analyze(run, object="Cube", analysis="transient", duration=duration, initial_temperature=100,
                        steps=8, mesh="coarse", convection=[{"faces": ["others"], "coefficient": h, "ambient": 20}],
                        probes=[[5, 5, 5]], until_temperature=60)
    assert r["analysis"] == "transient" and r["duration_s"] == approx(duration)
    assert len(r["series"]) == 9 and r["series"][0] == {"time_s": 0.0, "min_c": 100.0, "max_c": 100.0,
                                                        "probes_c": [100.0]}
    for row in r["series"]:
        exact = 20 + 80 * math.exp(-row["time_s"] / tau)
        assert row["probes_c"][0] == approx(exact, abs=0.1) and row["min_c"] == approx(exact, abs=0.1)
        assert row["max_c"] - row["min_c"] < 0.1  # one temperature throughout
    assert [row["time_s"] for row in r["series"]] == approx([duration * i / 8 for i in range(9)])
    end = 20 + 80 * math.exp(-2)  # 30.83 degrees C
    assert r["mean_c"] == approx(end, abs=0.1) and r["probes"][0]["temperature_c"] == approx(end, abs=0.1)
    # 60 degrees C is half-way: t = tau ln 2 = 139.7 s
    assert r["until"]["reached"] is True and r["until"]["time_s"] == approx(tau * math.log(2), rel=0.005)
    assert r["until"]["at"].startswith("anywhere")
    # the heat given off since the start: rho c V (T0 - T), and the flow at the end: h A (T - Tamb)
    assert r["stored_heat_j"] == approx(-rho * c * volume * (100 - end), rel=0.002)
    assert flow(r, "convection")["heat_flow_w"] == approx(-h * area * (end - 20), rel=0.01)
    assert r["balance"]["heat_in_w"] == 0 and r["balance"]["net_heat_w"] < 0 and "error_percent" not in r["balance"]
    assert r["steady_state"]["close"] is False and "not a steady state yet" in r["steady_state"]["note"]
    assert r["time_steps"]["increments"] == [24, 48] and r["time_steps"]["largest_difference_k"] < 1
    assert r["material"] == {"name": "Aluminium 6061-T6", "source": "assigned", "conductivity_w_m_k": 167.0,
                             "specific_heat_j_kg_k": 896.0, "density_kg_m3": 2700.0}
    assert "warnings" not in r and "not steady yet" in r["summary"] and "60 °C first reached after 139" in r["summary"]
    assert len(images) == 1 and r["plot"].startswith("temperature plot at the end")
    back = run("heat_results", object="Cube")
    assert back["series"] == r["series"] and back["until"] == r["until"] and back["stale"] is False
    # followed long enough (8 tau), it is close to the steady state: everything at the air's temperature
    r, _ = analyze(run, object="Cube", analysis="transient", duration=8 * tau, initial_temperature=100,
                   mesh="coarse", plot="none", convection=[{"faces": ["others"], "coefficient": h}])
    assert r["steady_state"]["close"] is True and r["max_c"] == approx(20 + 80 * math.exp(-8), abs=0.1)
    assert "close to the steady state" in r["summary"] and len(r["series"]) == 21  # 20 steps by default


@needs_solver
def test_small_block_cools_by_radiation(run, doc):
    import Part

    part(doc, "Cube", Part.makeBox(10, 10, 10))
    # a lumped block at 400 degrees C radiating to 20 degrees C: rho c V dT/dt = -sigma e A (T^4 - Tamb^4),
    # integrated here with the classical Runge-Kutta rule
    rho, c, volume, area, e = 2700.0, 896.0, 1e-6, 6e-4, 0.9

    def cooled(seconds, n=2000):
        def rate(t):
            return -SIGMA * e * area / (rho * c * volume) * (t ** 4 - 293.15 ** 4)

        t, dt = 673.15, seconds / n
        for _ in range(n):
            k1 = rate(t)
            k2 = rate(t + dt * k1 / 2)
            k3 = rate(t + dt * k2 / 2)
            k4 = rate(t + dt * k3)
            t += dt * (k1 + 2 * k2 + 2 * k3 + k4) / 6
        return t - 273.15

    r, _ = analyze(run, object="Cube", material="6061", analysis="transient", duration=600, steps=6,
                   initial_temperature=400, mesh="coarse", plot="none",
                   radiation=[{"faces": ["others"], "emissivity": e, "ambient": 20}])
    for row in r["series"][1:]:
        assert row["max_c"] == approx(cooled(row["time_s"]), abs=1.0)  # 254 degrees C after 100 s
    assert r["max_c"] == approx(cooled(600), abs=0.2)  # 90.3 degrees C
    rad = flow(r, "radiation")
    assert rad["heat_flow_w"] == approx(-SIGMA * e * area * ((r["mean_c"] + 273.15) ** 4 - 293.15 ** 4), rel=0.002)
    assert len(rad["faces"]) == 6 and len(rad["per_face"]) == 6


@needs_solver
def test_transient_without_the_second_run_and_with_the_direct_solver(run, doc, monkeypatch):
    import Part

    part(doc, "Bar", Part.makeBox(30, 5, 5))
    tau = 2700.0 * 896.0 * 750e-9 / (20.0 * 650e-6)  # rho c V / (h A) = 139.6 s
    args = dict(object="Bar", material="6061", analysis="transient", duration=tau, initial_temperature=100,
                steps=5, mesh="coarse", plot="none", convection=[{"faces": ["others"], "coefficient": 20}])
    # no time left for the run with half the time step: one run, first-order in time, and a warning
    monkeypatch.setattr(heat_tools, "SECOND_RUN_FACTOR", 1e9)
    r, _ = analyze(run, **args)
    assert r["time_steps"]["increments"] == [20] and "first-order accurate" in r["warnings"][0]
    # backward Euler with 20 steps over one time constant: (1 + 1/20)^-20 instead of exp(-1)
    euler = 20 + 80 * 1.05 ** -20
    assert r["max_c"] == approx(euler, abs=0.05) and euler > 20 + 80 * math.exp(-1) + 0.5
    # the iterative equation solver fails: the direct one takes over, with the same result
    decks = []
    solve = heat_tools._solve

    def failing(ccx, workdir, deck, *rest):
        decks.append("SOLVER=ITERATIVE SCALING" in deck)
        if len(decks) == 1:
            raise heat_tools.ToolError("CalculiX reported: *ERROR in the iterative solver")
        return solve(ccx, workdir, deck, *rest)

    monkeypatch.setattr(heat_tools, "_solve", failing)
    r2, _ = analyze(run, **args)
    assert decks == [True, False] and r2["max_c"] == approx(r["max_c"], abs=0.01)
    # the second run is stopped (out of time): the first run's result comes back with the reason
    monkeypatch.setattr(heat_tools, "SECOND_RUN_FACTOR", 0.0)
    decks.clear()

    def stopped(ccx, workdir, deck, *rest):
        decks.append(deck)
        if len(decks) == 2:
            raise heat_tools.ToolError("CalculiX took longer than 300 seconds and was stopped. Use a coarser mesh")
        return solve(ccx, workdir, deck, *rest)

    monkeypatch.setattr(heat_tools, "_solve", stopped)
    r3, _ = analyze(run, **args)
    assert r3["max_c"] == approx(r["max_c"], abs=0.01) and r3["time_steps"]["increments"] == [20]
    assert r3["warnings"][0].startswith("The second run with half the time step did not finish (CalculiX took "
                                        "longer than 300 seconds and was stopped), so the times are first-order")


@needs_solver
def test_heat_generated_in_a_cylinder_leaves_through_its_curved_faces(run, doc):
    import Part

    part(doc, "Rod", Part.makeCylinder(10, 20))
    # 3 W generated in the rod leave by convection: the area-weighted mean surface temperature follows from
    # the balance alone, Tamb + P / (h A) with A = 2 pi r (r + L). It tests the volume and the area of
    # curved elements as the solver integrates them: with flat ones the balance would be off by about 1 %
    area = 2 * math.pi * 0.01 * (0.01 + 0.02)
    r, _ = analyze(run, object="Rod", material="304", mesh="coarse", plot="none", heat_source=3,
                   convection=[{"faces": ["others"], "coefficient": 30, "ambient": 20}])
    film = flow(r, "convection")
    assert film["heat_flow_w"] == approx(-3, rel=1e-4) and r["balance"]["error_percent"] < 0.01
    assert film["area_mm2"] == approx(area * 1e6, rel=1e-3)
    assert film["mean_temperature_c"] == approx(20 + 3 / (30 * area), rel=1e-3)  # 73.05 degrees C
    assert r["max_c"] > film["mean_temperature_c"] and "nearest_faces" in r["max_at"]  # hottest inside


@needs_solver
def test_sudden_surface_temperature_follows_the_semi_infinite_solid(run, doc):
    import Part

    bar = part(doc, "Bar", Part.makeBox(100, 10, 10))
    end = plane_at(bar, "x", 0)
    # one end of a long bar jumps from 20 to 100 degrees C: T(x, t) = Ts + (T0 - Ts) erf(x / (2 sqrt(a t))),
    # a = k / (rho c) the diffusivity (15.3 mm^2/s for this steel); the far end does not feel it within 4 s
    a = K_S235 / (S235.density * C_S235) * 1e6
    xs = [5.0, 10.0, 20.0]
    r, _ = analyze(run, object="Bar", material="S235", analysis="transient", duration=4, initial_temperature=20,
                   steps=4, mesh="medium", plot="none", temperatures=[{"faces": [end], "temperature": 100}],
                   probes=[[x, 5, 5] for x in xs], until_temperature=50, until_probe=2)
    for row in r["series"][1:]:  # 1, 2, 3 and 4 s
        exact = [100 - 80 * math.erf(x / (2 * math.sqrt(a * row["time_s"]))) for x in xs]
        assert row["probes_c"] == approx(exact, abs=0.25)
    # 50 degrees C at x = 10 mm: erf(z) = 5/8 at z = 0.6266, t = (x / (2 z))^2 / a = 4.15 s: not within 4 s
    assert r["until"]["reached"] is False and r["until"]["at"] == "probe 2"
    assert r["max_c"] == approx(100) and r["min_c"] == approx(20, abs=0.05)
    assert r["steady_state"]["close"] is False
    # the heat entering through the hot end: k A (Ts - T0) / sqrt(pi a t)
    assert flow(r, "temperature")["heat_flow_w"] == approx(
        K_S235 * 1e-4 * 80 / math.sqrt(math.pi * a * 1e-6 * 4), rel=0.005)
    # and the heat taken up so far, its integral over time: 2 k A (Ts - T0) sqrt(t / (pi a))
    assert r["stored_heat_j"] == approx(2 * K_S235 * 1e-4 * 80 * math.sqrt(4 / (math.pi * a * 1e-6)), rel=0.005)
    # the jump is too fast for the first time steps: said in a note, as it lies before the first reported time
    assert "warnings" not in r and r["time_steps"]["note"].startswith("In the first 0.4 s")


@needs_solver
def test_result_in_the_web_view_and_a_custom_material(run, doc, ctx):
    wall(doc)
    ctx.state["browser_view"] = True
    r, _ = analyze(run, object="Wall", mesh="coarse", plot="none", conductivity_w_m_k=1.5,
                   temperatures=[{"faces": ["Face1"], "temperature": 80}],
                   convection=[{"faces": ["Face2"], "coefficient": 10}])
    view = fem_tools.view_result(ctx)
    assert view["title"] == "Temperature" and view["unit"] == "°C" and view["object"] == "Wall"
    assert view["lo"] == approx(r["min_c"], abs=1e-3) and view["hi"] == approx(80)
    assert r["material"] == {"name": "Custom", "source": "given", "conductivity_w_m_k": 1.5}
    # Q = (80 - 20) / (L / (k A) + 1 / (h A))
    assert flow(r, "temperature")["heat_flow_w"] == approx(60 / (0.02 / (1.5 * 2.5e-3) + 1 / (10 * 2.5e-3)), rel=1e-3)


def test_material_of_the_freecad_library(run, doc):
    from openfillet.tools import materials as mat

    if mat.material_manager() is None:
        pytest.skip("FreeCAD 1.0+ material library")
    obj = wall(doc)
    out = run("set_material", objects=["Wall"], material="PP-Generic")  # only in FreeCAD's library
    if out["source"] != "FreeCAD library":
        pytest.skip("this FreeCAD has no PP-Generic material")
    # its card gives 0.249 W/(m K) and 1920 J/(kg K)
    m, info = heat_tools.thermal_material(None, obj, {}, True)
    assert m.conductivity_w_m_k == approx(0.249) and m.specific_heat_j_kg_k == approx(1920)
    assert info["source"] == "assigned" and info["density_kg_m3"] == approx(out["density_kg_m3"], rel=1e-3)
    # a card without the properties gives nothing rather than not-a-number
    assert heat_tools.library_thermal(object()) == {"conductivity": None, "specific_heat": None}


def test_refusals(run, doc):
    import Part

    wall(doc)
    held = [{"faces": ["Face1"], "temperature": 100}]
    air = [{"faces": ["Face2"], "coefficient": 10}]
    # no material and no conductivity
    assert "Wall has no material" in refused(run, object="Wall", temperatures=held, convection=air)
    assert "conductivity_w_m_k" in refused(run, object="Wall", temperatures=held, convection=air)
    k = {"object": "Wall", "conductivity_w_m_k": 50}
    # nothing takes the heat away in a steady state
    text = refused(run, heat_flux=[{"faces": ["Face1"], "power": 10}], **k)
    assert "nothing takes the heat away" in text and "convection" in text and "transient" in text
    assert "nothing takes the heat away" in refused(run, heat_source=5, **k)
    assert "no thermal conditions" in refused(run, **k)
    # faces
    assert "Face9 does not exist" in refused(run, temperatures=[{"faces": ["Face9"], "temperature": 1}], **k)
    assert "Face1 is held at a temperature" in refused(
        run, temperatures=held, convection=[{"faces": ["Face1"], "coefficient": 10}], **k)
    assert "Face1 has two temperatures" in refused(
        run, temperatures=held + [{"faces": ["Face1", "Face2"], "temperature": 5}], **k)
    assert "Face2 is in two convection entries" in refused(run, temperatures=held, convection=air + air, **k)
    assert "'others' is for convection and radiation" in refused(
        run, temperatures=[{"faces": ["others"], "temperature": 5}], **k)
    assert "also has a thermal condition" in refused(run, temperatures=held, convection=air,
                                                     insulated_faces=["Face2"], **k)
    # values
    assert "either power" in refused(run, temperatures=held, heat_flux=[{"faces": ["Face2"]}], **k)
    assert "either power" in refused(run, temperatures=held,
                                     heat_flux=[{"faces": ["Face2"], "power": 1, "flux": 1}], **k)
    assert "emissivity" in refused(run, temperatures=held, radiation=[{"faces": ["Face2"], "emissivity": 0}], **k)
    assert "coefficient above 0" in refused(run, temperatures=held,
                                            convection=[{"faces": ["Face2"], "coefficient": 0}], **k)
    # steady and transient options
    assert "duration belongs to analysis='transient'" in refused(run, temperatures=held, duration=10, **k)
    assert "needs duration" in refused(run, temperatures=held, analysis="transient", **k)
    assert "specific heat" in refused(run, temperatures=held, analysis="transient", duration=10, **k)
    assert "needs the density" in refused(run, temperatures=held, analysis="transient", duration=10,
                                          specific_heat_j_kg_k=500, **k)
    assert "until_probe 2" in refused(run, temperatures=held, analysis="transient", duration=10, material="S235",
                                      probes=[[1, 1, 1]], until_probe=2, until_temperature=50, object="Wall")
    # not a solid, and no result yet
    part(doc, "Sheet", Part.makePlane(10, 10))
    assert "heat analysis needs a closed solid" in refused(run, object="Sheet", temperatures=held)
    res = run.raw("heat_results", object="Wall")
    assert res.is_error and "no heat analysis yet; run analyze_heat" in res.text


@needs_solver
def test_refusals_that_need_the_mesh(run, doc):
    wall(doc)
    k = {"object": "Wall", "conductivity_w_m_k": 50, "mesh": "coarse", "plot": "none"}
    held = [{"faces": ["Face1"], "temperature": 100}]
    text = refused(run, temperatures=held, convection=[{"faces": ["Face2"], "coefficient": 10}],
                   probes=[[10, 25, 25], [10, 25, 80]], **k)
    assert "probes[2] at [10, 25, 80] is outside the part" in text
    # an unusual coefficient is solved, with a warning
    r, _ = analyze(run, temperatures=held, convection=[{"faces": ["Face2"], "coefficient": 0.5}], **k)
    assert "unusual" in r["warnings"][0]
