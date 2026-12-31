"""Plasticity and inertia relief of analyze_stress on real FreeCAD parts, against analytic solutions.

Needs Gmsh and CalculiX like test_fem_freecad.py. Meshes are coarse or medium; the plastic solutions
take the longest (the file runs in about a minute)."""

import json
import math

from pytest import approx

from test_fem_freecad import analyze, needs_solver, part, plane_at

pytestmark = needs_solver

E, YIELD, TENSILE, ELONGATION = 210000.0, 235.0, 360.0, 0.26  # S235 in OpenFillet's table (MPa)
DENSITY = 7850.0  # kg/m^3


# ----------------------------------------------------------------------
# plasticity
# ----------------------------------------------------------------------

def quarter_bar(doc):
    """A 50 x 10 x 10 mm bar held on three symmetry planes (an eighth of a bar pulled at both ends), so
    that the stress is the same everywhere: force / area."""
    import Part

    bar = part(doc, "Bar", Part.makeBox(50, 10, 10))
    return {"object": "Bar", "symmetry_faces": [plane_at(bar, axis, 0) for axis in "xyz"], "material": "S235",
            "mesh": "coarse", "plot": "none"}, plane_at(bar, "x", 50)


def test_bar_pulled_beyond_yield_and_unloaded(run, doc):
    args, end = quarter_bar(doc)
    r, images = analyze(run, plasticity=True, unload=True, loads=[{"faces": [end], "force": 30000,
                                                                  "direction": [1, 0, 0]}],
                        **dict(args, plot="plastic_strain"))
    # the hardening line runs from yield to the tensile strength at the elongation at break:
    # H = (Rm - Re) / (A - Rm / E); at 300 MPa the plastic strain is (300 - Re) / H
    hardening = (TENSILE - YIELD) / (ELONGATION - TENSILE / E)
    strain = (300.0 - YIELD) / hardening  # 0.1343
    p = r["plasticity"]
    assert p["yielded"] is True and p["state"] == "through"
    assert p["max_plastic_strain_percent"] == approx(100 * strain, rel=0.01)
    assert p["yielded_volume_percent"] == approx(100.0)
    assert p["first_yield_load_factor"] == approx(YIELD / 300.0, rel=0.01)
    assert p["deflection_ratio"] == approx((300.0 / E + strain) / (300.0 / E), rel=0.01)
    assert p["elongation_at_break_percent"] == 26
    assert r["stress"]["max_von_mises_mpa"] == approx(300.0, rel=0.005)
    assert r["displacement"]["vector_mm"][0] == approx(50 * (300.0 / E + strain), rel=0.01)  # 6.79 mm
    # no "safety factor 0.78 against yield": a plastic result reports how far the yielding goes instead
    assert r["safety"]["safety_factor"] is None and "safety factor" not in r["summary"]
    assert "yields through a section" in r["summary"]
    assert not any("exceeds the yield strength" in w for w in r.get("warnings", []))
    # after unloading the plastic strain stays as a permanent elongation, with no stress left
    left = p["permanent"]
    assert left["vector_mm"][0] == approx(50 * strain, rel=0.01)  # 6.72 mm
    assert left["max_residual_stress_mpa"] < 0.01
    assert r["reaction_force_n"] == approx([-30000, 0, 0], abs=3) and r["equilibrium_error_percent"] < 0.1
    assert r["material"]["elongation_percent"] == 26 and r["material"]["tensile_strength_mpa"] == 360
    assert len(images) == 1 and r["plot"].startswith("plastic strain plot")
    back = run("stress_results", object="Bar")
    assert back["plasticity"]["state"] == "through" and back["stale"] is False


def test_bar_with_a_given_tangent_modulus_or_hardening_curve(run, doc):
    args, end = quarter_bar(doc)
    # E / 100 after yield (EN 1993-1-5 C.6 c): at 300 MPa the plastic strain is (300 - Re) (E - Et) / (E Et)
    r, _ = analyze(run, plasticity=True, unload=True, tangent_modulus_gpa=2.1,
                   loads=[{"faces": [end], "force": 30000, "direction": [1, 0, 0]}], **args)
    strain = (300.0 - YIELD) * (E - 2100.0) / (E * 2100.0)  # 3.06 %
    p = r["plasticity"]
    assert p["max_plastic_strain_percent"] == approx(100 * strain, rel=0.01)
    assert r["displacement"]["vector_mm"][0] == approx(50 * (300.0 / E + strain), rel=0.01)
    assert p["permanent"]["vector_mm"][0] == approx(50 * strain, rel=0.01)
    assert "tangent modulus of 2.1 GPa" in p["hardening"]
    # a tensile test's points: 285 MPa is half way up the piece from 235 MPa to 335 MPa at 5 %
    r, _ = analyze(run, plasticity=True, hardening_curve=[[235, 0], [335, 0.05], [400, 0.2]],
                   loads=[{"faces": [end], "force": 28500, "direction": [1, 0, 0]}], **args)
    assert r["plasticity"]["max_plastic_strain_percent"] == approx(2.5, rel=0.01)
    assert "3 points" in r["plasticity"]["hardening"] and r["material"]["yield_strength_mpa"] == 235
    # the curve's own yield strength counts, also when nothing yields
    r, _ = analyze(run, plasticity=True, hardening_curve=[[310, 0], [400, 0.2]],
                   loads=[{"faces": [end], "force": 28500, "direction": [1, 0, 0]}], **args)
    assert r["plasticity"]["yielded"] is False and r["safety"]["safety_factor"] == approx(310 / 285.0, rel=0.01)
    assert any("first point (310 MPa), not the material's 235 MPa" in n for n in r["material"]["notes"])


def test_bar_below_yield_does_not_yield_and_the_linear_result_stands(run, doc):
    args, end = quarter_bar(doc)
    r, _ = analyze(run, plasticity=True, unload=True,
                   loads=[{"faces": [end], "force": 20000, "direction": [1, 0, 0]}], **args)
    p = r["plasticity"]
    assert p["yielded"] is False and p["state"] == "none" and "linear result stands" in p["verdict"]
    assert p["max_plastic_strain_percent"] == 0 and p["yielded_volume_percent"] == 0
    assert p["permanent"]["max_displacement_mm"] == 0
    assert r["safety"]["safety_factor"] == approx(YIELD / 200.0, rel=0.01)
    assert r["stress"]["max_von_mises_mpa"] == approx(200.0, rel=0.005)


def test_bar_stretched_by_a_moved_face(run, doc):
    args, end = quarter_bar(doc)
    r, _ = analyze(run, plasticity=True, displacements=[{"faces": [end], "x": 0.5}], **args)
    # a strain of 1 %: sigma / E + (sigma - Re) / H = 0.01, so the plastic strain is (0.01 - Re / E) / (1 + H / E)
    hardening = (TENSILE - YIELD) / (ELONGATION - TENSILE / E)
    strain = (0.01 - YIELD / E) / (1 + hardening / E)  # 0.00886
    stress = YIELD + hardening * strain  # 239.3 MPa
    p = r["plasticity"]
    assert p["max_plastic_strain_percent"] == approx(100 * strain, rel=0.01)
    assert r["stress"]["max_von_mises_mpa"] == approx(stress, rel=0.005)
    pushed = [row for row in r["support_reactions_n"] if "moved" in row["support"]]
    assert len(pushed) == 1 and pushed[0]["force_n"][0] == approx(stress * 100, rel=0.005)  # stress x area
    # an elastic bar would push back with E x 0.01 = 2100 MPa: the moved face meets 11.4 % of that force
    assert p["force_ratio"] == approx(stress / (E * 0.01), rel=0.01) and "deflection_ratio" not in p
    assert p["state"] == "through" and "meet only 11.4 % of the force" in p["verdict"]
    assert p["yielded_volume_percent"] == approx(100.0) and "notes" not in p
    # unload takes forces away: a moved face stays moved
    res = run.raw("analyze_stress", plasticity=True, unload=True, displacements=[{"faces": [end], "x": 0.5}], **args)
    assert res.is_error and "plasticity does not go with unload with displacements" in res.text


def test_bar_pulled_beyond_its_tensile_strength_collapses_at_that_load(run, doc):
    args, end = quarter_bar(doc)
    res = run.raw("analyze_stress", plasticity=True,
                  loads=[{"faces": [end], "force": 40000, "direction": [1, 0, 0]}], **args)
    # 400 MPa is asked of a material that carries 360: the solution stops at 360 / 400 of the load
    assert res.is_error and "plastic collapse" in res.text
    assert "at 90 % of the loads" in res.text and "0.9 times the given loads" in res.text


def test_bar_with_large_deflection_follows_the_true_stress_curve(run, doc):
    args, end = quarter_bar(doc)
    r, _ = analyze(run, plasticity=True, large_deflection=True,
                   loads=[{"faces": [end], "force": 30000, "direction": [1, 0, 0]}], **args)
    # true stress against logarithmic strain: a line from Re to Rm (1 + A) at ln(1 + A) - Rm (1 + A) / E.
    # A force of 300 MPa x the first area: 300 L = Re + H (ln L - 300 L / E) for the stretch L
    top = TENSILE * (1 + ELONGATION)
    hardening = (top - YIELD) / (math.log(1 + ELONGATION) - top / E)
    low, high = 1.0, 1.26
    for _ in range(60):  # bisection
        stretch = 0.5 * (low + high)
        if 300.0 * stretch > YIELD + hardening * (math.log(stretch) - 300.0 * stretch / E):
            low = stretch
        else:
            high = stretch
    assert stretch == approx(1.110, abs=0.001)
    p = r["plasticity"]
    assert "true stress" in p["hardening"]
    assert p["max_plastic_strain_percent"] == approx(100 * (math.log(stretch) - 300.0 * stretch / E), rel=0.02)
    assert r["stress"]["max_von_mises_mpa"] == approx(300.0 * stretch, rel=0.01)  # 333 MPa on the smaller area
    assert r["displacement"]["vector_mm"][0] == approx(50 * (stretch - 1), rel=0.04)  # 5.5 mm, in load steps of 5 %
    assert r["large_deflection"] is True


def bending_specimen(doc):
    """Half of a beam 10 mm deep with a 60 mm long test length 10 mm wide (5 mm here) that widens to
    double over the next 40 mm, where the bending moment is put on: the wide end stays elastic."""
    import FreeCAD
    import Part

    outline = [(0, 0), (100, 0), (100, 10), (60, 5), (0, 5), (0, 0)]
    face = Part.Face(Part.makePolygon([FreeCAD.Vector(x, y, 0) for x, y in outline]))
    obj = part(doc, "Specimen", face.extrude(FreeCAD.Vector(0, 0, 10)))
    root, middle, end = plane_at(obj, "x", 0), plane_at(obj, "y", 0), plane_at(obj, "x", 100)
    # pure bending: the root and the middle plane are symmetry planes, and a soft spring stops the
    # drift along z that nothing else holds (it carries no force). No tensile strength: no hardening
    return {"object": "Specimen", "symmetry_faces": [root, middle], "material": "S235", "plasticity": True,
            "tensile_strength_mpa": YIELD, "plot": "none",
            "springs": [{"faces": [root], "stiffness": 1.0, "direction": ["z"]}]}, end


def bending_theory(m, steps=4000):
    """A rectangular section bent beyond first yield, no hardening: with m = M / M_y between 1 and 1.5 the
    curvature is kappa_y / sqrt(3 - 2 m) and the elastic core is sqrt(3 - 2 m) of the depth. Returns the
    end deflection and rotation of the specimen, elastic and plastic, per kappa_y, and the yielded share
    of its volume (6000 mm^3)."""
    out = {"elastic": [0.0, 0.0], "plastic": [0.0, 0.0], "share": 0.0}
    dx = 100.0 / steps
    for k in range(steps):
        x = (k + 0.5) * dx
        width = 5.0 if x <= 60 else 5.0 + 5.0 * (x - 60) / 40.0
        local = m * 5.0 / width  # M / M_y of this section
        for name, kappa in (("elastic", local), ("plastic", local if local <= 1 else 1 / math.sqrt(3 - 2 * local))):
            out[name][0] += kappa * (100.0 - x) * dx
            out[name][1] += kappa * dx
        if local > 1:
            out["share"] += width * 10.0 * (1 - math.sqrt(3 - 2 * local)) * dx / 6000.0
    return out


def test_bending_between_first_yield_and_the_plastic_moment(run, doc):
    args, end = bending_specimen(doc)
    first_yield = YIELD * 5 * 10 ** 2 / 6.0 / 1000.0  # M_y = Re b h^2 / 6, in N m
    kappa_y = 2 * YIELD / (E * 10)  # curvature at first yield, 1/mm

    # below first yield nothing yields
    r, _ = analyze(run, mesh="coarse", unload=True, loads=[{"faces": [end], "moment": [0, 0.85 * first_yield, 0]}],
                   **args)
    assert r["plasticity"]["state"] == "none" and r["plasticity"]["permanent"]["max_displacement_mm"] == 0

    # at 1.4 M_y the outer 55 % of the depth has yielded along the test length
    r, _ = analyze(run, mesh="medium", unload=True, loads=[{"faces": [end], "moment": [0, 1.4 * first_yield, 0]}],
                   **args)
    theory = bending_theory(1.4)
    p = r["plasticity"]
    assert p["state"] == "spread" and p["yielded"] is True
    assert abs(r["displacement"]["vector_mm"][2]) == approx(theory["plastic"][0] * kappa_y, rel=0.03)  # 2.32 mm
    assert p["deflection_ratio"] == approx(theory["plastic"][1] / theory["elastic"][1], rel=0.03)  # 1.43
    assert p["yielded_volume_percent"] == approx(100 * theory["share"], rel=0.05)  # 30.8 %
    surface = (1 / math.sqrt(3 - 2 * 1.4) - 1) * YIELD / E  # plastic strain at the surface: 0.138 %
    assert 100 * surface * 0.95 < p["max_plastic_strain_percent"] < 100 * surface * 1.5  # a little more at the corner
    assert r["stress"]["max_von_mises_mpa"] == approx(YIELD, rel=0.01)  # the stress stays at yield
    assert any("not hardening" in note for note in p["notes"])
    # unloading is elastic: what stays is the plastic less the elastic deflection
    left = p["permanent"]
    assert abs(left["vector_mm"][2]) == approx((theory["plastic"][0] - theory["elastic"][0]) * kappa_y, rel=0.06)
    assert 0 < left["max_residual_stress_mpa"] < YIELD
    spring = [row for row in r["support_reactions_n"] if "elastic" in row["support"]][0]
    assert abs(spring["force_n"][2]) < 1e-6  # the spring only stops the drift

    # the plastic moment is 1.5 M_y (shape factor of a rectangle): at 1.6 M_y the beam folds
    res = run.raw("analyze_stress", mesh="coarse", loads=[{"faces": [end], "moment": [0, 1.6 * first_yield, 0]}],
                  **args)
    if res.is_error:
        assert "plastic collapse" in res.text
    else:
        failed = json.loads(res.text)["plasticity"]
        assert failed["state"] in ("through", "tears") and failed["deflection_ratio"] > 10


def test_plate_with_a_hole_yields_only_at_the_hole(run, doc):
    import FreeCAD
    import Part

    plate = part(doc, "Plate", Part.makeBox(100, 40, 5).cut(Part.makeCylinder(5, 5, FreeCAD.Vector(50, 20, 0))))
    hole = ["Face%d" % (i + 1) for i, f in enumerate(plate.Shape.Faces) if type(f.Surface).__name__ == "Cylinder"]
    r, _ = analyze(run, object="Plate", fixed_faces=[plane_at(plate, "x", 0)], material="S235", mesh="coarse",
                   plasticity=True, unload=True, plot="none", report_faces=hole,
                   loads=[{"faces": [plane_at(plate, "x", 100)], "force": 30000, "direction": [1, 0, 0]}])
    net = 30000 / ((40 - 10) * 5.0)  # 200 MPa in the section through the hole: below yield
    assert net < YIELD
    p = r["plasticity"]
    peak = p["linear"]["max_von_mises_mpa"]
    assert peak == approx(2.43 * net, rel=0.05)  # stress concentration of a hole a quarter of the width
    assert p["state"] == "local" and set(p["faces"]) <= set(hole)
    assert 0.3 < p["yielded_volume_percent"] < 3 and p["deflection_ratio"] < 1.05
    assert p["first_yield_load_factor"] == approx(YIELD / peak, rel=0.01)
    # the local plastic strain lies between the two classic notch estimates for a material that does not
    # harden: Glinka's (equal strain energy) (K^2 - Re^2) / (2 E Re) and Neuber's K^2 / (E Re) - Re / E
    glinka = (peak ** 2 - YIELD ** 2) / (2 * E * YIELD)
    neuber = peak ** 2 / (E * YIELD) - YIELD / E
    assert 100 * glinka < p["max_plastic_strain_percent"] < 100 * neuber
    assert r["stress"]["max_von_mises_mpa"] == approx(YIELD, rel=0.02)
    left = p["permanent"]
    assert 0 < left["max_displacement_mm"] < 0.1 * r["displacement"]["max_displacement_mm"]
    assert 0 < left["max_residual_stress_mpa"] <= YIELD * 1.02
    assert "local yielding" in r["summary"] and "After unloading" in r["summary"]
    # a reported face of a part that yields has its plastic strain, not a safety factor against yield
    assert max(row["max_plastic_strain_percent"] for row in r["faces"]) == p["max_plastic_strain_percent"]
    assert not any("safety_factor" in row for row in r["faces"])


def test_plasticity_refusals(run, doc):
    args, end = quarter_bar(doc)
    load = [{"faces": [end], "force": 30000, "direction": [1, 0, 0]}]

    def refused(**more):
        res = run.raw("analyze_stress", loads=load, **dict(args, **more))
        assert res.is_error, res.text
        return res.text

    assert "plasticity needs a yield strength" in refused(plasticity=True, material="grey cast iron")
    assert "plasticity does not go with fatigue" in refused(plasticity=True, fatigue={"stress_ratio": 0})
    assert "plasticity does not go with check_convergence" in refused(plasticity=True, check_convergence=True)
    assert "plasticity does not go with temperature_change" in refused(plasticity=True, temperature_change=50)
    assert "plasticity belongs to a static analysis" in refused(plasticity=True, analysis="buckling")
    assert "unload belongs to a plastic analysis" in refused(unload=True)
    assert "plot='plastic_strain' needs plasticity" in refused(plot="plastic_strain")


# ----------------------------------------------------------------------
# inertia relief
# ----------------------------------------------------------------------

def steel_bar(doc, length=200.0):
    import Part

    bar = part(doc, "Link", Part.makeBox(length, 10, 10))
    return {"object": "Link", "inertia_relief": True, "material": "S235", "mesh": "coarse", "plot": "none"}, \
        plane_at(bar, "x", 0), plane_at(bar, "x", length)


def check_free(r, mass):
    """What every inertia-relief result has: the mass, no force at the restraints, balanced loads."""
    relief = r["inertia_relief"]
    assert relief["mass_kg"] == approx(mass, rel=1e-3)
    assert relief["restraint_reaction_percent"] < 1e-4 and r["equilibrium_error_percent"] < 1e-4
    assert r["supports"] == ["none: a free part, its inertia balances the loads (inertia relief)"]
    return relief


def test_free_bar_pushed_at_one_end(run, doc):
    import FreeCAD
    import Part

    # two boxes fused: one solid whose side faces are split at mid-length, to read the stress there
    two = Part.makeBox(50, 10, 10).fuse(Part.makeBox(50, 10, 10, FreeCAD.Vector(50, 0, 0)))
    bar = part(doc, "Pushed", two)
    assert len(bar.Shape.Solids) == 1 and len(bar.Shape.Faces) == 10
    far_half = ["Face%d" % (i + 1) for i, f in enumerate(bar.Shape.Faces) if 60 < f.CenterOfMass.x < 90]
    r, images = analyze(run, object="Pushed", inertia_relief=True, material="S235", mesh="coarse",
                        report_faces=far_half, loads=[{"faces": [plane_at(bar, "x", 0)], "force": 1000,
                                                       "direction": [1, 0, 0]}])
    mass = DENSITY * 100 * 10 * 10 * 1e-9  # 0.0785 kg
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([1000 / mass, 0, 0], rel=1e-3, abs=1e-3)  # a = F / m
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 0], abs=1e-3)
    assert relief["net_force_n"] == approx([1000, 0, 0], abs=1e-6)
    assert relief["centre_of_mass_mm"] == approx([50, 5, 5], abs=1e-3)
    # the axial force falls in a straight line from F at the pushed end to nothing at the free one:
    # F / A = 10 MPa at the end, F / (2 A) = 5 MPa at mid-length (the highest on the far half's faces)
    assert r["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.02)
    assert r["stress"]["location_mm"][0] == approx(0.0, abs=1e-6) and r["stress"]["mostly"] == "compression"
    for row in r["faces"]:
        assert row["max_von_mises_mpa"] == approx(5.0, rel=0.02) and row["location_mm"][0] == approx(50.0, abs=1e-6)
    # the strain is -F (1 - x / L) / (E A); measured from the part's mean position the pushed end has moved
    # F L / (3 E A) = 0.00159 mm inwards
    assert r["displacement"]["vector_mm"][0] == approx(1000 * 100 / (3 * E * 100), rel=0.02)
    assert "rigid body" in relief["displacement_reference"]
    assert len(images) == 1 and "Free part (inertia relief)" in r["summary"]


def test_free_beam_bends_under_its_own_inertia(run, doc):
    args, left, right = steel_bar(doc)
    r, _ = analyze(run, loads=[{"faces": [left], "force": 200, "direction": [0, 0, 1]},
                               {"faces": [right], "force": 200, "direction": [0, 0, 1]}], **args)
    mass = DENSITY * 200 * 10 * 10 * 1e-9
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([0, 0, 400 / mass], rel=1e-3, abs=1e-3)
    # the inertia load is uniform, P / L: at mid-length M = (P / 2)(L / 2) - (P / 2)(L / 4) = P L / 8
    moment = 400 * 200 / 8.0
    assert r["stress"]["max_von_mises_mpa"] == approx(moment * 6 / (10 * 10 ** 2), rel=0.02)  # 60 MPa
    assert r["stress"]["location_mm"][0] == approx(100.0, abs=8)


def test_spinning_free_bar_and_a_link_swung_about_its_end(run, doc):
    args, left, _right = steel_bar(doc)
    mass = DENSITY * 200 * 10 * 10 * 1e-9
    omega = 3000 * 2 * math.pi / 60
    # spinning about its middle: sigma = rho omega^2 L^2 / 8 at the centre, as for a bar held at a hub
    r, _ = analyze(run, rotation={"rpm": 3000, "axis": [0, 0, 1]}, **args)
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([0, 0, 0], abs=1e-6)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 0], abs=1e-6)
    assert r["stress"]["max_von_mises_mpa"] == approx(DENSITY * omega ** 2 * 0.2 ** 2 / 8 / 1e6, rel=0.02)  # 3.87 MPa
    assert r["stress"]["location_mm"][0] == approx(100.0, abs=10)
    assert r["loads"] == ["rotation 3000 rpm about [0, 0, 1] through [100, 5, 5]"]

    # swung about a pin at its end at the same speed, as simulate_dynamics hands it over: the pin's pull
    # m omega^2 L / 2 as a load, the spin as rotation, gravity along -Y, and inertia relief. The stress is
    # that of a bar spinning about its end, rho omega^2 L^2 / 2 at the pin; gravity only adds to the
    # acceleration (a free part in free fall carries no stress)
    pull = mass * omega ** 2 * 0.1
    r, _ = analyze(run, rotation={"rpm": 3000, "axis": [0, 0, 1], "point": [0, 5, 5]}, gravity_direction=[0, -1, 0],
                   loads=[{"faces": [left], "force": pull, "direction": [-1, 0, 0]}], **args)
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([-omega ** 2 * 0.1, -9.81, 0], rel=1e-3, abs=1e-3)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 0], abs=1e-3)
    assert r["stress"]["max_von_mises_mpa"] == approx(DENSITY * omega ** 2 * 0.2 ** 2 / 2 / 1e6, rel=0.02)  # 15.5 MPa
    assert r["stress"]["location_mm"][0] == approx(0.0, abs=1e-6)
    assert "gravity (self-weight) along [0, -1, 0]" in r["loads"]
    assert any("spins about its centre of mass" in note for note in r["notes"])


def test_free_beam_pushed_across_at_one_end_turns_and_bends(run, doc):
    args, _left, right = steel_bar(doc)
    force, length = 200.0, 200.0
    r, _ = analyze(run, loads=[{"faces": [right], "force": force, "direction": [0, 1, 0]}], **args)
    mass = DENSITY * 200 * 10 * 10 * 1e-9
    inertia = mass * (0.2 ** 2 + 0.01 ** 2) / 12  # a box about the axis through its centre: m (L^2 + b^2) / 12
    relief = check_free(r, mass)
    # the centre of mass goes at F / m, and the beam turns about it at F (L / 2) / I = 38 121 rad/s^2
    assert relief["acceleration_m_s2"] == approx([0, force / mass, 0], rel=1e-3, abs=1e-3)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, force * 0.1 / inertia], rel=1e-3, abs=1e-3)
    assert relief["net_moment_n_m"] == approx([0, 0, 20.0], abs=1e-6)
    # the inertia load per length is -(F / L)(6 x / L - 2), so M(x) = F x^2 (L - x) / L^2: largest at
    # two thirds of the length, 4 F L / 27
    moment = 4 * force * length / 27
    assert r["stress"]["max_von_mises_mpa"] == approx(moment * 6 / (10 * 10 ** 2), rel=0.02)  # 35.6 MPa
    assert r["stress"]["location_mm"][0] == approx(2 * length / 3, abs=15)


def test_moments_and_remote_loads_as_a_motion_simulation_hands_them_over(run, doc):
    import FreeCAD
    import Part

    # two boxes fused: the side faces of the first half end at mid-length, to read the stress there
    rod = part(doc, "Rod", Part.makeBox(100, 10, 10).fuse(Part.makeBox(100, 10, 10, FreeCAD.Vector(100, 0, 0))))
    left, right = plane_at(rod, "x", 0), plane_at(rod, "x", 200)
    near = ["Face%d" % (i + 1) for i, f in enumerate(rod.Shape.Faces) if 20 < f.CenterOfMass.x < 80]
    args = {"object": "Rod", "inertia_relief": True, "material": "S235", "mesh": "coarse", "plot": "none",
            "report_faces": near}
    mass = DENSITY * 200 * 10 * 10 * 1e-9
    inertia = mass * (0.2 ** 2 + 0.01 ** 2) / 12
    section = 10 * 10 ** 2 / 6.0  # mm^3

    def at_mid_length(r):
        assert all(row["location_mm"][0] == approx(100.0, abs=1e-6) for row in r["faces"])
        return max(row["max_von_mises_mpa"] for row in r["faces"])

    # a moment M on one end: no push, alpha = M / I, and M(x) = M x^2 (3 L - 2 x) / L^3, half of it at mid-length
    r, _ = analyze(run, loads=[{"faces": [right], "moment": [0, 0, 20]}], **args)
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([0, 0, 0], abs=1e-6)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 20.0 / inertia], rel=1e-3, abs=1e-3)
    assert at_mid_length(r) == approx(10000 / section, rel=0.02)  # 60 MPa
    assert r["stress"]["max_von_mises_mpa"] == approx(20000 / section, rel=0.03)  # all of it at the loaded end

    # a force on the end face's bracket that acts at the centre of mass: no turning, a uniform inertia load
    # F / L, and F L / 8 at mid-length
    r, _ = analyze(run, loads=[{"faces": [right], "force": 200, "direction": [0, 1, 0], "point": [100, 5, 5]}], **args)
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([0, 200 / mass, 0], rel=1e-3, abs=1e-3)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 0], abs=1e-3)
    assert at_mid_length(r) == approx(200 * 200 / 8 / section, rel=0.02)  # 30 MPa

    # everything at once: swung about a pin at its end at 3000 rpm (the pin's pull as a remote load
    # along the rod, the spin as rotation), gravity along -Y, and a moment on the other end. Stresses add:
    # at mid-length rho omega^2 (L^2 - (L / 2)^2) / 2 = 11.6 MPa of tension and 60 MPa of bending
    omega = 3000 * 2 * math.pi / 60
    r, _ = analyze(run, rotation={"rpm": 3000, "axis": [0, 0, 1], "point": [100, 5, 5]}, gravity_direction=[0, -1, 0],
                   loads=[{"faces": [left], "force": mass * omega ** 2 * 0.1, "direction": [-1, 0, 0],
                           "point": [-20, 5, 5]},
                          {"faces": [right], "moment": [0, 0, 20]}], **args)
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([-omega ** 2 * 0.1, -9.81, 0], rel=1e-3, abs=1e-3)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 20.0 / inertia], rel=1e-3, abs=1e-3)
    spin = DENSITY * omega ** 2 * (0.2 ** 2 - 0.1 ** 2) / 2 / 1e6
    assert at_mid_length(r) == approx(spin + 10000 / section, rel=0.02)  # 71.6 MPa
    assert not any("spins about its centre of mass" in note for note in r.get("notes", []))  # the point is the centre


def test_spin_about_an_axis_that_is_not_a_principal_axis_turns_the_part(run, doc):
    args, _left, _right = steel_bar(doc)
    omega = 3000 * 2 * math.pi / 60
    r, _ = analyze(run, rotation={"rpm": 3000, "axis": [1, 1, 0]}, **args)
    relief = check_free(r, DENSITY * 200 * 10 * 10 * 1e-9)
    # Euler's equation without a moment: I alpha = -omega x (I omega). For a rod along x spun about an axis
    # at 45 degrees in the xy plane that is alpha_z = -(omega^2 / 2)(L^2 - b^2) / (L^2 + b^2)
    turn = -(omega ** 2 / 2) * (200.0 ** 2 - 10.0 ** 2) / (200.0 ** 2 + 10.0 ** 2)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, turn], rel=1e-3, abs=1e-2)
    assert relief["acceleration_m_s2"] == approx([0, 0, 0], abs=1e-6)
    # what is left along the rod is the centrifugal pull of a spin at omega / sqrt(2) across it:
    # rho (omega^2 / 2) L^2 / 8 at the centre, half of the stress of the same speed about Z
    assert r["stress"]["max_von_mises_mpa"] == approx(DENSITY * omega ** 2 / 2 * 0.2 ** 2 / 8 / 1e6, rel=0.03)
    assert r["stress"]["location_mm"][0] == approx(100.0, abs=10)


def test_balanced_loads_give_no_acceleration_and_the_stress_of_the_held_bar(run, doc):
    args, left, right = steel_bar(doc)
    r, _ = analyze(run, loads=[{"faces": [left], "force": 1000, "direction": [-1, 0, 0]},
                               {"faces": [right], "force": 1000, "direction": [1, 0, 0]}], **args)
    relief = check_free(r, DENSITY * 200 * 10 * 10 * 1e-9)
    assert relief["acceleration_m_s2"] == approx([0, 0, 0], abs=1e-6)
    assert relief["angular_acceleration_rad_s2"] == approx([0, 0, 0], abs=1e-6)
    held, _ = analyze(run, object="Link", fixed_faces=[left], material="S235", mesh="coarse", plot="none",
                      loads=[{"faces": [right], "force": 1000, "direction": [1, 0, 0]}])
    away = held["stress"].get("away_from_supports", held["stress"])
    assert r["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.01)  # F / A everywhere
    assert away["max_von_mises_mpa"] == approx(r["stress"]["max_von_mises_mpa"], rel=0.02)
    # stretched by F L / (E A) = 0.00952 mm: each end moves half of it from the middle
    assert r["displacement"]["max_displacement_mm"] == approx(1000 * 200 / (E * 100) / 2, rel=0.02)


def test_free_fall_carries_no_stress_and_gravity_can_point_anywhere(run, doc):
    args, left, _right = steel_bar(doc)
    mass = DENSITY * 200 * 10 * 10 * 1e-9
    r, _ = analyze(run, gravity_direction=[0, -2, 0], **args)  # only the direction counts
    relief = check_free(r, mass)
    assert relief["acceleration_m_s2"] == approx([0, -9.81, 0], abs=1e-6)
    assert r["stress"]["max_von_mises_mpa"] < 1e-9
    # held at one end instead, the support takes the weight, along +Y
    held, _ = analyze(run, object="Link", fixed_faces=[left], material="S235", mesh="coarse", plot="none",
                      gravity_direction=[0, -1, 0])
    assert held["reaction_force_n"] == approx([0, mass * 9.81, 0], abs=1e-3)
    assert held["loads"] == ["gravity (self-weight) along [0, -1, 0]"]


def test_inertia_relief_refusals(run, doc):
    args, left, right = steel_bar(doc)
    load = [{"faces": [right], "force": 1000, "direction": [1, 0, 0]}]

    def refused(**more):
        res = run.raw("analyze_stress", loads=load, **dict(args, **more))
        assert res.is_error, res.text
        return res.text

    assert "leave out fixed_faces" in refused(fixed_faces=[left])
    assert "inertia_relief belongs to a static analysis" in refused(analysis="modal")
    assert "inertia_relief does not go with large_deflection" in refused(large_deflection=True)
    assert "plasticity does not go with inertia_relief" in refused(plasticity=True)
    assert "needs a density" in refused(material=None, youngs_modulus_gpa=210, poisson_ratio=0.3)
    assert "gravity_direction must not be [0, 0, 0]" in refused(gravity_direction=[0, 0, 0])
