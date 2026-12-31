"""Heat transfer (analyze_heat) on real FreeCAD parts, against textbook solutions.

Needs Gmsh and CalculiX (ccx), like tests/freecad/test_fem_freecad.py; without them the file is skipped
(and fails where OPENFILLET_REQUIRE_FEM says they must be there). Meshes are coarse or medium so the
file runs in well under a minute."""

import json
import math

from pytest import approx

from openfillet.tools import fem_tools
from test_fem_freecad import face_of, needs_solver, part, plane_at

pytestmark = needs_solver
SIGMA = 5.670374419e-8  # W/(m² K⁴)


def heat(run, **args):
    args.setdefault("plot", "none")
    res = run.raw("analyze_heat", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def flow(r, start):
    rows = [row for row in r["heat_flow"] if row["boundary"].startswith(start)]
    assert len(rows) == 1, r["heat_flow"]
    return rows[0]


def pipe(doc, inner=10.0, outer=20.0, length=30.0):
    import Part

    obj = part(doc, "Pipe", Part.makeCylinder(outer, length).cut(Part.makeCylinder(inner, length)))
    walls = sorted(face_of(obj, "Cylinder"), key=lambda n: obj.Shape.getElement(n).Area)
    return obj, walls[0], walls[1]  # the bore, the outside


def test_pipe_wall_conducts_radially(run, doc):
    """A stainless pipe wall between 80 °C inside and 20 °C outside: Q = 2 pi k L dT / ln(ro / ri), with a
    logarithmic temperature across the wall. Curved faces on both sides."""
    obj, bore, outside = pipe(doc)
    run("set_material", objects=["Pipe"], material="304")
    before = [o.Name for o in doc.Objects]
    r, images = heat(run, object="Pipe", plot="temperature",
                     temperatures=[{"faces": [bore], "temperature": 80}, {"faces": [outside], "temperature": 20}])
    q = 2 * math.pi * 16.2 * 0.03 * 60 / math.log(2.0)  # 264 W
    assert flow(r, "held: %s at 80" % bore)["heat_w"] == approx(q, rel=0.01)
    assert flow(r, "held: %s at 20" % outside)["heat_w"] == approx(-q, rel=0.01)
    assert r["balance"]["ok"] and r["balance"]["heat_in_w"] == approx(q, rel=0.01)
    assert r["temperature"]["max_c"] == 80.0 and r["temperature"]["min_c"] == 20.0
    # the flux is highest at the bore: q / (2 pi ri L)
    assert r["heat_flux"]["max_w_m2"] == approx(q / (2 * math.pi * 0.01 * 0.03), rel=0.05)
    assert bore in r["heat_flux"]["faces"]
    assert r["material"] == {"name": "Stainless steel 304", "source": "assigned", "conductivity_w_m_k": 16.2}
    assert len(images) == 1 and r["plot"].startswith("temperature plot")
    # nothing was added to the document but the stored result, a hidden property
    assert [o.Name for o in doc.Objects] == before
    assert "Hidden" in obj.getPropertyStatus("CopilotHeat")
    stored = run("stress_results", object="Pipe")
    assert stored["analysis"] == "steady" and stored["temperature"] == r["temperature"] and stored["stale"] is False
    assert "inputs" not in stored


def test_pipe_between_two_fluids(run, doc):
    """Hot water inside (h = 2000) and air outside (h = 15): the three resistances in series,
    1 / (hi Ai) + ln(ro / ri) / (2 pi k L) + 1 / (ho Ao). The ends are insulated."""
    _obj, bore, outside = pipe(doc)
    r, _ = heat(run, object="Pipe", material="304",
                convection=[{"faces": [bore], "coefficient": 2000, "ambient": 80},
                            {"faces": [outside], "coefficient": 15, "ambient": 20}])
    length = 0.03
    resistance = (1 / (2000 * 2 * math.pi * 0.01 * length) + math.log(2.0) / (2 * math.pi * 16.2 * length)
                  + 1 / (15 * 2 * math.pi * 0.02 * length))
    q = 60 / resistance  # 3.3 W: the air outside decides it
    assert flow(r, "convection 2000")["heat_w"] == approx(q, rel=0.01)
    assert flow(r, "convection 15")["heat_w"] == approx(-q, rel=0.01)
    assert flow(r, "convection 15")["mean_c"] == approx(20 + q / (15 * 2 * math.pi * 0.02 * length), abs=0.1)
    assert r["balance"]["ok"] and len(r["insulated_faces"]) == 2
    assert "thermal_resistance" not in r  # nothing is put in as a power


def test_fin_matches_fin_theory(run, doc):
    """A straight aluminium fin, its root held at 80 °C in 20 °C air (h = 25, tip included):
    theta_tip / theta_root = 1 / (cosh mL + (h / mk) sinh mL) and
    Q = sqrt(h P k A) theta_root (sinh mL + (h / mk) cosh mL) / (cosh mL + (h / mk) sinh mL)."""
    import Part

    obj = part(doc, "Fin", Part.makeBox(50, 40, 3))
    run("set_material", objects=["Fin"], material="6061")
    root, tip = plane_at(obj, "x", 0), plane_at(obj, "x", 50)
    r, _ = heat(run, object="Fin", temperatures=[{"faces": [root], "temperature": 80}],
                convection=[{"faces": ["others"], "coefficient": 25, "ambient": 20}], report_faces=[tip])
    h, k, perimeter, area, length = 25.0, 167.0, 2 * (0.040 + 0.003), 0.040 * 0.003, 0.050
    m = math.sqrt(h * perimeter / (k * area))
    hm = h / (m * k)
    denominator = math.cosh(m * length) + hm * math.sinh(m * length)
    q = math.sqrt(h * perimeter * k * area) * 60 * (math.sinh(m * length) + hm * math.cosh(m * length)) / denominator
    assert flow(r, "held:")["heat_w"] == approx(q, rel=0.01)  # 6.07 W
    assert r["faces"]["mean_c"] == approx(20 + 60 / denominator, abs=0.2)
    assert flow(r, "convection")["boundary"] == "convection 25 W/(m²·K) to 20 °C on the other 5 faces"
    assert r["temperature"]["max_c"] == 80.0 and root in r["temperature"]["max_at"]["faces"]


def test_heat_sink_reports_its_thermal_resistance(run, doc, ctx):
    """A finned heat sink with 10 W on its underside in 25 °C air: all the heat leaves by convection, the
    mean surface temperature is the ambient plus P / (h A), and the resistance is the rise over the power."""
    import FreeCAD
    import Part

    shape = Part.makeBox(40, 40, 4)
    for i in range(5):
        shape = shape.fuse(Part.makeBox(2, 40, 16, FreeCAD.Vector(2 + i * 8.5, 0, 4)))
    obj = part(doc, "Sink", shape.removeSplitter())
    run("set_material", objects=["Sink"], material="6061")
    under = plane_at(obj, "z", 0)
    ctx.state["browser_view"] = True
    r, images = heat(run, object="Sink", heat=[{"faces": [under], "power": 10}], mesh="coarse", plot="temperature",
                     convection=[{"faces": ["others"], "coefficient": 12, "ambient": 25}], max_temperature=85)
    wetted = (obj.Shape.Area - obj.Shape.getElement(under).Area) * 1e-6  # m²
    conv = flow(r, "convection")
    assert conv["heat_w"] == approx(-10.0, rel=1e-3) and flow(r, "10 W into")["heat_w"] == approx(10.0)
    assert conv["mean_c"] == approx(25 + 10 / (12 * wetted), abs=0.1)
    res = r["thermal_resistance"]
    assert res["to_c"] == 25 and res["power_w"] == approx(10.0)
    assert res["k_per_w"] == approx((r["temperature"]["max_c"] - 25) / 10, rel=1e-3)
    assert res["k_per_w"] > 1 / (12 * wetted)  # never better than an isothermal sink
    assert under in r["temperature"]["max_at"]["faces"]
    assert r["limit"]["ok"] == (r["temperature"]["max_c"] <= 85) and "Limit 85 °C" in r["summary"]
    assert len(images) == 1
    view = fem_tools.view_result(ctx)
    assert view["object"] == "Sink" and view["title"] == "Temperature" and view["unit"] == "°C"
    assert view["lo"] == approx(r["temperature"]["min_c"], abs=0.01) and view["hi"] == approx(r["temperature"]["max_c"], abs=0.01)
    # with radiation as well the sink runs cooler, and the two shares add up to the power
    r2, _ = heat(run, object="Sink", heat=[{"faces": [under], "power": 10}], mesh="coarse",
                 convection=[{"faces": ["others"], "coefficient": 12, "ambient": 25}],
                 radiation=[{"faces": ["others"], "emissivity": 0.85, "ambient": 25}])
    assert r2["temperature"]["max_c"] < r["temperature"]["max_c"] - 3
    assert flow(r2, "convection")["heat_w"] + flow(r2, "radiation")["heat_w"] == approx(-10.0, rel=1e-3)
    mean = flow(r2, "radiation")["mean_c"]
    assert flow(r2, "radiation")["heat_w"] == approx(
        -0.85 * SIGMA * wetted * ((mean + 273.15) ** 4 - 298.15 ** 4), rel=0.01)


def test_sphere_cools_like_a_lumped_body(run, doc):
    """An aluminium ball (r = 10 mm) at 150 °C dropped into 20 °C air with h = 20: Biot number 0.0004, so
    T = 20 + 130 exp(-t / tau) with tau = rho c r / (3 h) = 403 s."""
    import Part

    part(doc, "Ball", Part.makeSphere(10))
    run("set_material", objects=["Ball"], material="6061")
    r, _ = heat(run, object="Ball", analysis="transient", duration=800, initial_temperature=150,
                convection=[{"faces": ["Face1"], "coefficient": 20, "ambient": 20}], target_temperature=60)
    tau = 2700 * 896 * 0.010 / (3 * 20)
    for row in r["history"]:
        assert row["mean_c"] == approx(20 + 130 * math.exp(-row["time_s"] / tau), abs=1.5)
    assert r["reaches"]["mean_s"] == approx(-tau * math.log(40 / 130.0), rel=0.04)
    mass = 2700 * 4 / 3.0 * math.pi * 0.010 ** 3
    assert r["heat_stored_j"] == approx(mass * 896 * (r["temperature"]["mean_c"] - 150), rel=0.01)
    assert r["mesh"]["fineness"] == "coarse" and r["material"]["specific_heat_j_kg_k"] == 896
    stored = run("stress_results", object="Ball")
    assert stored["analysis"] == "transient" and len(stored["history"]) == 21


def test_thermal_stress_of_a_bar_held_at_both_ends(run, doc):
    """A steel bar between two walls with one end at 20 °C and the other at 120 °C: it wants to grow by
    alpha x 50 K (the mean rise) x its length and cannot, so it is squeezed with E alpha 50 = 126 MPa, and
    pushes on the walls with that times its section. analyze_stress takes the temperatures from the heat
    analysis. (The hot end is held along the bar only, so it can still grow sideways.)"""
    import Part

    obj = part(doc, "Bar", Part.makeBox(100, 10, 10))
    run("set_material", objects=["Bar"], material="S235")
    left, right = plane_at(obj, "x", 0), plane_at(obj, "x", 100)
    h, _ = heat(run, object="Bar", mesh="coarse", temperatures=[{"faces": [left], "temperature": 20},
                                                             {"faces": [right], "temperature": 120}])
    assert flow(h, "held: %s at 120" % right)["heat_w"] == approx(53.3 * 1e-4 * 100 / 0.1, rel=1e-3)  # k A dT / L
    walls = dict(object="Bar", fixed_faces=[left], displacements=[{"faces": [right], "x": 0}], heat_analysis=True,
                 plot="none")
    res = run.raw("analyze_stress", mesh="coarse", **walls)
    assert not res.is_error, res.text
    s = json.loads(res.text)
    sigma = 210000 * 12e-6 * 50
    # the cold end's ideal clamp also stops the bar bulging sideways there: the usual peak at a fixed face
    assert s["stress"]["at_support"] and s["stress"]["away_from_supports"]["max_von_mises_mpa"] == approx(sigma, rel=0.04)
    pushes = [abs(row["force_n"][0]) for row in s["support_reactions_n"]]
    assert pushes == approx([sigma * 100, sigma * 100], rel=0.02)  # 12.6 kN on each wall
    assert s["temperature"] == {"min_c": 20.0, "max_c": 120.0}
    assert s["loads"][0].startswith("heat analysis: temperature: %s at 20" % left)
    both = run("stress_results", object="Bar")
    assert both["stress"] == s["stress"] and both["heat"]["temperature"]["max_c"] == 120.0
    # the part changes: the heat analysis no longer fits it
    obj.Shape = Part.makeBox(120, 10, 10)
    doc.recompute()
    res = run.raw("analyze_stress", **walls)
    assert res.is_error and "has changed since its heat analysis" in res.text
    assert run("stress_results", object="Bar")["heat"]["stale"] is True


def test_material_from_freecads_library_and_what_is_missing(run, doc, App):
    import Part

    part(doc, "Block", Part.makeBox(30, 20, 10))
    args = dict(object="Block", temperatures=[{"faces": ["Face1"], "temperature": 60}],
                convection=[{"faces": ["Face2"], "coefficient": 50, "ambient": 20}], mesh="coarse")
    res = run.raw("analyze_heat", plot="none", **args)
    assert res.is_error and "Block has no material" in res.text
    res = run.raw("analyze_heat", plot="none", material="oak", **args)
    assert res.is_error and "no thermal conductivity" in res.text and "conductivity_w_m_k" in res.text
    r, _ = heat(run, material="oak", conductivity_w_m_k=0.17, **args)
    assert r["material"]["conductivity_w_m_k"] == 0.17
    # 1D: q = dT / (L / k + 1 / h)
    assert flow(r, "held:")["heat_w"] == approx(40 / (0.03 / 0.17 + 1 / 50.0) * 20e-3 * 10e-3, rel=0.01)
    if int(App.Version()[0]) < 1:
        return
    lookup = run.raw("set_material", objects=["Block"], material="PP-Generic")
    if lookup.is_error:  # this FreeCAD's library has no such card
        return
    r, _ = heat(run, **args)
    assert r["material"]["source"] == "assigned"
    assert 0.1 < r["material"]["conductivity_w_m_k"] < 0.5  # polypropylene: 0.249 W/(m K) on FreeCAD's card
    r, _ = heat(run, object="Block", analysis="transient", duration=60, initial_temperature=80, mesh="coarse",
                convection=[{"faces": ["others"], "coefficient": 50, "ambient": 20}])
    assert 1500 < r["material"]["specific_heat_j_kg_k"] < 2200  # 1920 J/(kg K) on the card
    assert r["temperature"]["min_c"] < 80 and r["temperature"]["max_c"] <= 80.0
