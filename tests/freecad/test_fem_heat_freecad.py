"""analyze_heat on real FreeCAD parts, against hand calculations: conduction along a bar, a cube that
cools in air, a cube that radiates, and the thermal stress of a bar that cannot expand. Needs Gmsh and
CalculiX like test_fem_freecad."""

import json
import math

from pytest import approx

from test_fem_freecad import needs_solver, part, plane_at

SIGMA = 5.670374419e-8


def heat(run, **args):
    res = run.raw("analyze_heat", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def bar(doc):
    import Part

    return part(doc, "Bar", Part.makeBox(100, 10, 10))


def cube(doc):
    import Part

    return part(doc, "Cube", Part.makeBox(10, 10, 10))


@needs_solver
def test_heat_through_a_bar_into_a_cooled_end(run, doc):
    b = bar(doc)
    hot, cold = plane_at(b, "x", 0), plane_at(b, "x", 100)
    r, images = heat(run, object="Bar", conductivity_w_m_k=50, mesh="coarse", report_faces=[hot, cold],
                     heat=[{"faces": [hot], "power_w": 2}], convection=[{"faces": [cold], "coefficient": 500}])
    # 2 W through 100 mm^2: the cooled end sits 2 / (500 * 1e-4) = 40 K above the air, and the bar drops
    # another q L / k = 2e4 * 0.1 / 50 = 40 K along its length
    assert r["analysis"] == "heat" and r["state"] == "steady"
    t = r["temperature"]
    assert t["max_c"] == approx(100.0, abs=0.05) and t["min_c"] == approx(60.0, abs=0.05)
    assert t["mean_c"] == approx(80.0, abs=0.05) and hot in t["max_at"]["faces"] and cold in t["min_at"]["faces"]
    assert r["heat_flow"]["in_w"] == approx(2.0) and r["heat_flow"]["out_w"] == approx(2.0, rel=1e-3)
    assert [row["mean_c"] for row in r["faces"]] == approx([100.0, 60.0], abs=0.05)
    assert r["material"] == {"name": "Custom", "source": "given", "conductivity_w_m_k": 50.0}
    assert r["heat"] == ["2 W into %s" % hot, "convection 500 W/(m^2 K) to 20 °C on %s" % cold]
    assert "in steady state: 60 to 100 °C" in r["summary"] and "2 W in, 2 W out" in r["summary"]
    assert len(images) == 1 and "temperature plot" in r["plot"]
    stored = run("stress_results", object="Bar")
    assert stored["analysis"] == "heat" and stored["temperature"]["max_c"] == t["max_c"] and not stored["stale"]


@needs_solver
def test_faces_held_at_temperatures_conduct_between_them(run, doc):
    b = bar(doc)
    hot, cold = plane_at(b, "x", 0), plane_at(b, "x", 100)
    r, _ = heat(run, object="Bar", material="S235", mesh="coarse", plot="none",
                temperatures=[{"faces": [hot], "temperature": 120}, {"faces": [cold], "temperature": 20}])
    watts = 53.0 * 1e-4 * 100 / 0.1  # k A dT / L
    assert r["heat_flow"]["in_w"] == approx(watts, rel=1e-3) and r["heat_flow"]["out_w"] == approx(watts, rel=1e-3)
    assert {row["through"]: row["out_w"] for row in r["heat_flow"]["by_boundary"]} == approx(
        {"%s held at 120 °C" % hot: -watts, "%s held at 20 °C" % cold: watts}, rel=1e-3)
    assert r["temperature"]["mean_c"] == approx(70.0, abs=0.05) and "plot" not in r
    assert r["material"]["name"] == "Structural steel S235" and r["material"]["conductivity_w_m_k"] == 53.0


@needs_solver
def test_small_cube_cools_in_air_like_a_lumped_mass(run, doc):
    cube(doc)
    # aluminium conducts so well that the cube stays at one temperature (Biot number 5e-4):
    # T = 20 + 80 exp(-t / tau), tau = rho c V / (h A)
    tau = 2700 * 896 * 1e-6 / (50 * 6e-4)  # 80.6 s
    r, images = heat(run, object="Cube", material="6061", mesh="coarse", initial_c=100, duration_s=round(tau, 2),
                     target_c=60, convection=[{"coefficient": 50}])
    assert r["state"] == "transient" and r["duration_s"] == round(tau, 2)
    t = r["temperature"]
    assert t["mean_c"] == approx(20 + 80 / math.e, abs=0.8)  # 49.4 °C; the time steps make it 0.5 K late
    assert t["max_c"] - t["min_c"] < 0.2
    rows = r["history"]
    assert rows[0]["time_s"] == 0 and rows[0]["mean_c"] == 100 and rows[-1]["time_s"] == approx(tau, rel=1e-3)
    assert len(rows) <= 16 and all(a["mean_c"] > b["mean_c"] for a, b in zip(rows, rows[1:]))
    for row in rows[1:]:
        assert row["mean_c"] == approx(20 + 80 * math.exp(-row["time_s"] / tau), abs=0.8)
    assert r["target"]["hottest_point_s"] == approx(tau * math.log(2), rel=0.03)  # 55.9 s
    assert "the whole part has cooled to 60 °C" in r["target"]["verdict"]
    assert r["settling"]["steady"] is False and r["settling"]["heading_for_mean_c"] == approx(20.0, abs=4)
    flow = r["heat_flow"]
    assert flow["out_w"] == approx(50 * 6e-4 * (t["mean_c"] - 20), rel=0.01) and flow["stored_w"] == approx(-flow["out_w"])
    assert r["material"]["specific_heat_j_kg_k"] == 896.0 and r["material"]["density_kg_m3"] == 2700.0
    assert "after %g s" % round(tau, 2) in r["summary"] and len(images) == 1
    # all six faces took the convection
    assert r["heat"] == ["convection 50 W/(m^2 K) to 20 °C on Face1, Face2, Face3, Face4, Face5, Face6"]


@needs_solver
def test_cube_that_makes_heat_radiates_it_away(run, doc):
    cube(doc)
    r, _ = heat(run, object="Cube", material="6061", mesh="coarse", plot="none", heat_generation_w=1.0,
                radiation=[{"emissivity": 0.8}])
    kelvin = (1.0 / (0.8 * SIGMA * 6e-4) + 293.15 ** 4) ** 0.25  # 185.2 °C
    assert r["temperature"]["mean_c"] == approx(kelvin - 273.15, abs=0.3)
    assert r["heat_flow"]["out_w"] == approx(1.0, rel=0.005) and r["heat_flow"]["sources_w"] == 1.0
    assert any("faces that see each other" in n for n in r["notes"])
    assert "1 W generated inside the part" in r["heat"]


@needs_solver
def test_wood_from_the_library_says_which_way_its_conductivity_is(run, doc):
    b = bar(doc)
    r, _ = heat(run, object="Bar", material="oak", mesh="coarse", plot="none",
                temperatures=[{"faces": [plane_at(b, "x", 0)], "temperature": 60},
                              {"faces": [plane_at(b, "x", 100)], "temperature": 20}])
    # q = k A dT / L with the library's 0.19 W/(m K): 0.19 * 1e-4 * 40 / 0.1 = 7.6 mW
    assert r["heat_flow"]["in_w"] == approx(0.0076, rel=0.01)
    assert r["material"]["conductivity_w_m_k"] == 0.19
    assert any("across the grain" in n for n in r["material"]["notes"])


@needs_solver
def test_insulated_and_heated_faces_take_no_convection(run, doc):
    b = bar(doc)
    hot, cut = plane_at(b, "x", 0), plane_at(b, "x", 100)
    r, _ = heat(run, object="Bar", material="S235", mesh="coarse", plot="none", ambient_c=30,
                heat=[{"faces": [hot], "power_w": 0.5}], insulated_faces=[cut], convection=[{"coefficient": 25}])
    sides = sorted(f for f in ("Face%d" % i for i in range(1, 7)) if f not in (hot, cut))
    assert r["heat"][1] == "convection 25 W/(m^2 K) to 30 °C on %s" % ", ".join(sides)
    # the four sides (4000 mm^2) give off 0.5 W at a mean of 0.5 / (25 * 4e-3) = 5 K above the air
    assert r["heat_flow"]["out_w"] == approx(0.5, rel=0.01) and r["temperature"]["min_c"] > 30
    assert r["temperature"]["max_c"] > r["temperature"]["mean_c"] > 31


@needs_solver
def test_bar_that_cannot_expand_gets_thermal_stress(run, doc):
    b = bar(doc)
    ends = [plane_at(b, "x", 0), plane_at(b, "x", 100)]
    # held between its ends (free to get thicker) and 100 K warmer all over: -E alpha dT
    r, images = heat(run, object="Bar", material="S235", mesh="coarse", plot="stress",
                     temperatures=[{"faces": ends, "temperature": 120}],
                     supports=[{"faces": ends, "fix": ["x"]}, {"faces": [plane_at(b, "y", 0)], "fix": ["y"]},
                               {"faces": [plane_at(b, "z", 0)], "fix": ["z"]}])
    stress = 210000 * 12e-6 * 100  # 252 MPa
    assert r["temperature"]["min_c"] == approx(120.0, abs=0.01)
    assert r["stress"]["max_von_mises_mpa"] == approx(stress, rel=0.005) and r["stress"]["mostly"] == "compression"
    assert r["safety"]["safety_factor"] == approx(235 / stress, rel=0.005)
    assert r["displacement"]["max_displacement_mm"] == approx(1.3 * 12e-6 * 100 * 10 * math.sqrt(2), rel=0.01)
    assert r["material"]["thermal_expansion_um_m_k"] == 12.0 and r["material"]["youngs_modulus_gpa"] == 210.0
    assert "Thermal stress up to" in r["summary"] and len(images) == 1 and "stress plot" in r["plot"]
    assert any("free of stress at 20 °C" in n for n in r["notes"])
    assert len(r["supports"]) == 3


@needs_solver
def test_stress_results_keeps_heat_beside_the_stress_analysis(run, doc):
    b = bar(doc)
    hot, cold = plane_at(b, "x", 0), plane_at(b, "x", 100)
    res = run.raw("analyze_stress", object="Bar", material="S235", mesh="coarse", plot="none", fixed_faces=[hot],
                  loads=[{"faces": [cold], "force": 100, "direction": [0, 0, -1]}])
    assert not res.is_error, res.text
    heat(run, object="Bar", material="S235", mesh="coarse", plot="none", heat=[{"faces": [hot], "power_w": 1}],
         convection=[{"faces": [cold], "coefficient": 100}])
    stored = run("stress_results", object="Bar")
    assert "stress" in stored and stored["heat"]["analysis"] == "heat"
    assert stored["heat"]["temperature"]["max_c"] > 100


def test_what_cannot_be_solved_is_refused_with_what_to_give(run, doc):
    b = bar(doc)
    hot, cold = plane_at(b, "x", 0), plane_at(b, "x", 100)

    def refused(**args):
        res = run.raw("analyze_heat", object=args.pop("object", "Bar"), **args)
        assert res.is_error, res.text
        return res.text

    assert "nothing heats or cools the part" in refused(material="S235")
    assert "nowhere to go" in refused(material="S235", heat=[{"faces": [hot], "power_w": 2}])
    assert "give duration_s" in refused(material="S235", heat=[{"faces": [hot], "power_w": 2}], target_c=50,
                                        convection=[{"coefficient": 10}])
    assert "plot='stress' needs supports" in refused(material="S235", heat=[{"faces": [hot], "power_w": 2}],
                                                     convection=[{"coefficient": 10}], plot="stress")
    assert "leave out duration_s" in refused(material="S235", heat=[{"faces": [hot], "power_w": 2}], duration_s=10,
                                             fixed_faces=[cold])
    assert "has no material" in refused(heat=[{"faces": [hot], "power_w": 2}], convection=[{"coefficient": 10}])
    assert "thermal conductivity of MDF is not known" in refused(
        material="MDF", heat=[{"faces": [hot], "power_w": 2}], convection=[{"coefficient": 10}])
    assert "specific heat of Custom is not known" in refused(
        conductivity_w_m_k=1.0, heat=[{"faces": [hot], "power_w": 2}], duration_s=60)
    assert "is held at a temperature" in refused(
        material="S235", temperatures=[{"faces": [hot], "temperature": 80}],
        convection=[{"faces": [hot], "coefficient": 10}])
    assert "is in two convection entries" in refused(
        material="S235", heat=[{"faces": [hot], "power_w": 2}],
        convection=[{"faces": [cold], "coefficient": 10}, {"faces": [cold], "coefficient": 20}])
    assert "emissivity must be <= 1" in refused(
        material="S235", heat=[{"faces": [hot], "power_w": 2}], radiation=[{"emissivity": 1.5}])
