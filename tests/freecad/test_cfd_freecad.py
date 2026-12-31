"""Flow analysis (analyze_flow, flow_results) on real FreeCAD parts.

The checks of the tool's inputs run everywhere. The analyses need OpenFOAM (an openfoam.com
release; see docs/cfd.md for installing it) and are skipped without it. They are compared with
textbook values on coarse meshes and take about a minute and a half together. Set
OPENFILLET_REQUIRE_CFD=1 where they must run: without OpenFOAM they then fail instead of being
skipped. CI does, with conda-forge's package in an environment of its own, which OPENFILLET_OPENFOAM
points at."""

import json
import math
import os
import tempfile

import pytest
from pytest import approx

from openfillet.cfd import openfoam, selfcheck
from openfillet.tools import cfd_tools, fem_tools

HAVE_OPENFOAM = openfoam.find() is not None
if not HAVE_OPENFOAM and os.environ.get("OPENFILLET_REQUIRE_CFD"):  # CI installs it: never skip there
    raise RuntimeError("OPENFILLET_REQUIRE_CFD is set but OpenFOAM was not found")
needs_openfoam = pytest.mark.skipif(not HAVE_OPENFOAM, reason="OpenFOAM is not installed")


def part(doc, name, shape):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj


def plane_at(obj, axis, value):
    """The planar face whose centre lies at ``value`` on ``axis`` ('x', 'y' or 'z')."""
    found = ["Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces) if type(f.Surface).__name__ == "Plane"
             and abs(getattr(f.CenterOfMass, axis) - value) < 1e-6]
    assert len(found) == 1, found
    return found[0]


def bore(doc, App, diameter=20.0, length=400.0):
    """The water in a straight pipe along x."""
    import Part

    return part(doc, "Bore", Part.makeCylinder(diameter / 2, length, App.Vector(0, 0, 0), App.Vector(1, 0, 0)))


def analyze(run, **args):
    res = run.raw("analyze_flow", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def error(run, **args):
    res = run.raw("analyze_flow", **args)
    assert res.is_error, res.text
    return res.text


# ----------------------------------------------------------------------
# inputs
# ----------------------------------------------------------------------

def test_missing_openfoam_says_how_to_get_it(run, doc, monkeypatch):
    import Part

    part(doc, "Body", Part.makeBox(40, 20, 10))
    monkeypatch.setattr(cfd_tools.openfoam, "find", lambda: None)
    text = error(run, object="Body", speed=10)
    assert "OpenFOAM" in text and "apt install openfoam" in text and openfoam.ENV_VAR in text
    assert "has no flow analysis yet" in run.raw("flow_results", object="Body").text


def test_setup_errors_tell_the_model_what_to_do(run, doc, App, monkeypatch, tmp_path):
    import Mesh
    import Part

    monkeypatch.setattr(cfd_tools.openfoam, "find", lambda: None)  # nothing below gets as far as a solver
    part(doc, "Body", Part.makeBox(40, 20, 10))
    water = bore(doc, App)
    inlet, outlet = plane_at(water, "x", 0), plane_at(water, "x", 400)
    openings = dict(inlets=[{"faces": [inlet], "velocity": 0.05}], outlets=[{"faces": [outlet]}])

    assert "needs 'speed'" in error(run, object="Body")
    assert "up direction is along the flow" in error(run, object="Body", speed=5, direction=[0, 0, 1], up=[0, 0, 2])
    assert "ground_clearance needs a ground" in error(run, object="Body", speed=5, ground_clearance=3)
    assert "belongs to flow='through'" in error(run, object="Body", speed=5, flow="around", **openings)
    assert "belongs to flow='around'" in error(run, object="Bore", speed=5, **openings)
    assert "unknown fluid" in error(run, object="Body", speed=5, fluid="custard")
    assert "Mach 0.87" in error(run, object="Body", speed=300)
    assert "needs 'inlets'" in error(run, object="Bore", flow="through")
    assert "does not exist; the part has Face1 to Face3" in error(
        run, object="Bore", inlets=[{"faces": ["Face7"], "velocity": 1}], outlets=[{"faces": [outlet]}])
    assert "the fluid needs walls" in error(run, object="Bore", inlets=[{"faces": [inlet, "Face1"], "velocity": 1}],
                                            outlets=[{"faces": [outlet]}])

    part(doc, "Sheet", Part.makePlane(30, 20))
    assert "is not a solid" in error(run, object="Sheet", speed=5)
    assert "the fluid's volume" in error(run, object="Sheet", inlets=[{"faces": ["Face1"], "velocity": 1}],
                                         outlets=[{"faces": ["Face1"]}])
    two = part(doc, "Two", Part.makeCompound([Part.makeBox(5, 5, 5), Part.makeBox(5, 5, 5, App.Vector(20, 0, 0))]))
    assert "2 separate solids" in error(run, object=two.Name, **openings)

    points, triangles = Part.makeBox(10, 10, 10).tessellate(0.1)
    open_mesh = Mesh.Mesh([tuple(tuple(points[i]) for i in t) for t in triangles[:-2]])  # a box without a lid
    scan = doc.addObject("Mesh::Feature", "Scan")
    scan.Mesh = open_mesh
    assert "open edges" in error(run, object="Scan", speed=5)
    assert "mesh_to_solid" in error(run, object="Scan", **openings)

    taken = tmp_path / "taken"
    taken.mkdir()
    assert "exists already" in error(run, object="Body", speed=5, keep_case=str(taken))
    assert "section_normal has no length" in error(run, object="Body", speed=5, section_normal=[0, 0, 0])
    # with everything in order, the analysis gets as far as looking for OpenFOAM
    assert "OpenFOAM, the flow solver, was not found" in error(run, object="Bore", **openings)
    assert "OpenFOAM, the flow solver, was not found" in error(run, object="Body", speed=5, ground="moving")


def test_failed_run_says_why_and_keeps_its_case_when_asked(run, doc, monkeypatch, tmp_path):
    import Part

    part(doc, "Body", Part.makeBox(40, 20, 10))
    monkeypatch.setattr(cfd_tools.openfoam, "find", lambda: openfoam.Install("direct", "/nowhere/bin"))
    monkeypatch.setattr(cfd_tools.selfcheck, "verify", lambda install, folder, cancelled=None: None)

    def no_mesh(install, folder, setup, timeout, cancelled=None):
        assert os.path.isfile(os.path.join(folder, "system", "snappyHexMeshDict"))
        raise openfoam.FoamError("snappyHexMesh failed: the surface is not closed")

    monkeypatch.setattr(cfd_tools.analysis, "build_mesh", no_mesh)
    before = set(os.listdir(tempfile.gettempdir()))
    text = error(run, object="Body", speed=10)
    assert "analyze_flow: snappyHexMesh failed: the surface is not closed" in text and "kept" not in text
    kept = tmp_path / "failed-case"
    text = error(run, object="Body", speed=10, keep_case=str(kept))
    assert "the surface is not closed. The case, with the programs' logs, is kept in %s" % kept in text
    assert (kept / "constant" / "triSurface" / "part.stl").is_file() and (kept / "0" / "U").is_file()
    # the working folder is removed either way, and nothing is stored on the part
    assert not [n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("openfillet_cfd_")]
    assert "has no flow analysis yet" in run.raw("flow_results", object="Body").text

    def stopped(install, folder, setup, timeout, cancelled=None):
        raise openfoam.Stopped()

    monkeypatch.setattr(cfd_tools.analysis, "build_mesh", stopped)
    assert "the flow analysis was stopped" in error(run, object="Body", speed=10)

    # an installation whose solver computes wrongly is refused before anything is meshed
    def miscomputes(install, folder, cancelled=None):
        assert not os.path.exists(folder) and os.path.isdir(os.path.dirname(folder))
        raise openfoam.FoamError(selfcheck.FAILED % ("2412", install.describe(), "the viscous forces are off",
                                                     openfoam.ENV_VAR))

    monkeypatch.setattr(cfd_tools.selfcheck, "verify", miscomputes)
    monkeypatch.setattr(cfd_tools.analysis, "build_mesh", no_mesh)
    text = error(run, object="Body", speed=10)
    assert "fails a check of its flow solver" in text and "cannot be trusted" in text and "snappyHexMesh" not in text


def test_parts_are_read_in_document_coordinates(doc, App):
    import Part

    water = bore(doc, App)
    inlet, outlet = plane_at(water, "x", 0), plane_at(water, "x", 400)
    args = {"inlets": [{"faces": [inlet], "flow_rate": 6}], "outlets": [{"faces": [outlet], "pressure": 300}]}
    from openfillet.cfd import case, fluids

    prepared = cfd_tools.prepare_through(water, args, fluids.lookup("water"), case.FINENESS["coarse"])
    setup = prepared.setup
    first, last = setup.openings
    assert first.kind == "inlet" and first.flow_rate == approx(1e-4) and first.area == approx(math.pi * 1e-4)
    assert first.centre == approx((0, 0, 0), abs=1e-9) and abs(first.normal[0]) == approx(1.0)
    assert last.kind == "outlet" and last.pressure == 300 and last.centre == approx((0.4, 0, 0), abs=1e-9)
    assert setup.speed == approx(1e-4 / (math.pi * 1e-4)) and setup.length == approx(0.02)
    assert setup.reynolds == approx(6340, rel=0.01) and setup.turbulent  # 0.32 m/s of water in 20 mm
    assert set(prepared.surface) == {"wall", "inlet_1", "outlet_1"}
    assert setup.mesh.cell == approx(0.02 * 0.4 / 0.41 / 10, rel=1e-3)  # hydraulic diameter over ten cells
    location = setup.mesh.location  # a point in the water, well away from the wall
    assert 0 < location[0] < 0.4 and math.hypot(location[1], location[2]) < 0.006
    assert prepared.plane[0] == approx((0, 0, 0), abs=1e-9) and prepared.plane[1] == (0.0, -1.0, 0.0)  # side view

    # a part in a stream: turned so that x runs downstream and z up
    body = part(doc, "Body", Part.makeBox(40, 20, 10, App.Vector(100, 0, 0)))
    around = cfd_tools.prepare_around(body, {"speed": 20, "direction": [0, -1, 0], "reference_area": 500,
                                             "moment_about": [100, 0, 0]},
                                      fluids.lookup("air"), case.FINENESS["coarse"])
    assert around.frontal_area == approx(40 * 10 * 1e-6, rel=0.02) and around.reference_area == approx(5e-4)
    assert around.hi[0] - around.lo[0] == approx(0.02) and around.hi[2] - around.lo[2] == approx(0.01)
    assert around.setup.turbulent and around.setup.reynolds == approx(20 * 0.04 / fluids.lookup("air").kinematic)
    assert around.info["flow_direction"] == [0.0, -1.0, 0.0] and around.info["moment_about_mm"] == approx([100, 0, 0])
    assert around.fingerprint == fem_tools.fingerprint(body.Shape) and around.warnings == []

    # rounded shapes in turbulent flow below the drag crisis: the result says the drag is a lower bound
    ball = part(doc, "Ball", Part.makeSphere(10))
    rod = part(doc, "Rod", Part.makeCylinder(5, 60))
    for obj, speed, warned in ((ball, 50, True), (rod, 20, True), (ball, 0.05, False), (ball, 400, False),
                               (body, 20, False)):
        found = cfd_tools.prepare_around(obj, {"speed": speed}, fluids.lookup("air"), case.FINENESS["coarse"])
        assert [w for w in found.warnings if "lower bound" in w] == ([cfd_tools.SMOOTH_BODY] if warned else []), (
            obj.Name, speed, found.setup.reynolds)


# ----------------------------------------------------------------------
# analyses
# ----------------------------------------------------------------------

@needs_openfoam
def test_the_installed_solver_passes_the_check(tmp_path):
    install = openfoam.find()
    selfcheck._checked.pop(install, None)
    selfcheck.verify(install, str(tmp_path / "duct"))  # FoamError if this OpenFOAM computes wrongly
    assert selfcheck._checked[install] is None
    u, p = selfcheck.read_duct(str(tmp_path / "duct"))
    middle = u[18][4][4]
    assert 1.9 * selfcheck.SPEED < middle < 2.2 * selfcheck.SPEED  # 2.096 in a square duct; 8 cells across here
    assert u[18][0][4] == approx(u[18][4][0], rel=1e-3) and p[4][4][4] > p[20][4][4] > 0


@needs_openfoam
def test_laminar_pipe_pressure_drop_matches_theory(run, doc, App, ctx):
    water = bore(doc, App)
    inlet, outlet = plane_at(water, "x", 0), plane_at(water, "x", 400)
    doc.openTransaction("before")
    doc.commitTransaction()
    out, images = analyze(run, object="Bore", fluid="water", mesh="coarse",
                          inlets=[{"faces": [inlet], "velocity": 0.05}], outlets=[{"faces": [outlet]}])
    assert out["flow"] == "through" and out["flow_model"] == "laminar" and out["settled"]
    assert out["reynolds"] == approx(996, rel=0.01) and out["fluid"]["name"] == "water"
    # a developing laminar flow (Shah's correlation for the entrance of a pipe): fully developed friction
    # alone, 32 mu L V / D^2 = 1.6 Pa, is well under it at this length
    rho, mu, speed, d, length = 998.2, 1.002e-3, 0.05, 0.02, 0.4
    x = length / (d * rho * speed * d / mu)
    shah = 0.5 * rho * speed ** 2 * (13.74 * math.sqrt(x) + (1.25 + 64 * x - 13.74 * math.sqrt(x))
                                     / (1 + 0.00021 / x ** 2))
    assert shah == approx(2.91, rel=0.01)
    assert out["pressure_drop_pa"] == approx(shah, rel=0.10)
    assert out["inlets"][0]["faces"] == [inlet] and out["inlets"][0]["flow_l_min"] == approx(0.9425, rel=0.01)
    assert out["outlets"][0]["share_of_flow"] == 1.0 and abs(out["flow_imbalance_percent"]) < 0.1
    assert out["outlets"][0]["pressure_pa"] == 0.0 and out["max_speed_m_s"] > 1.5 * 0.05  # the core speeds up
    assert out["force_on_walls_n"][0] > 0 and out["mesh"]["cells"] > 5000 and "y_plus_mean" not in out["mesh"]
    assert "OpenFOAM" in out["solver"] and "warnings" not in out and "accuracy" in out
    assert len(images) == 1 and "speed on a cut through the flow" in out["plot"]

    stored = run("flow_results", object="Bore")
    assert stored["pressure_drop_pa"] == out["pressure_drop_pa"] and stored["stale"] is False
    assert "time_s" not in stored and "fingerprint" not in stored
    assert cfd_tools.PROP_RESULT in water.PropertiesList
    assert fem_tools.view_result(ctx) is None  # only the web app's 3D view asks for the coloured result

    doc.undo()  # the stored result is one undo step
    assert cfd_tools.PROP_RESULT not in water.PropertiesList or not getattr(water, cfd_tools.PROP_RESULT)
    doc.redo()
    import Part

    water.Shape = Part.makeCylinder(12, 400, App.Vector(0, 0, 0), App.Vector(1, 0, 0))
    doc.recompute()
    stale = run("flow_results", object="Bore")
    assert stale["stale"] is True and "run analyze_flow again" in stale["note"]


@needs_openfoam
def test_sphere_drag_at_reynolds_100(run, doc):
    import Part

    part(doc, "Ball", Part.makeSphere(10))
    out, images = analyze(run, object="Ball", speed=0.0753, mesh="coarse", plot="pressure")
    assert out["flow"] == "around" and out["flow_model"] == "laminar" and out["settled"]
    assert out["reynolds"] == approx(100, rel=0.01) and out["frontal_area_mm2"] == approx(math.pi * 100, rel=0.01)
    # the standard drag curve of a sphere (Schiller and Naumann): 24 / Re x (1 + 0.15 Re^0.687) = 1.09 at Re 100,
    # of which a little under half is pressure
    assert out["drag_coefficient"] == approx(24 / 100 * (1 + 0.15 * 100 ** 0.687), rel=0.10)
    assert 0.35 < out["pressure_share_of_drag"] < 0.6
    assert abs(out["lift_coefficient"]) < 0.05 and abs(out["side_force_n"]) < 0.05 * out["drag_n"]
    assert out["force_n"][0] == approx(out["drag_n"]) and out["flow_direction"] == [1.0, 0.0, 0.0]
    assert out["drag_power_w"] == approx(out["drag_n"] * 0.0753, rel=1e-3)
    assert out["surface_pressure_pa"]["max"] == approx(out["dynamic_pressure_pa"], rel=0.25)  # the stagnation point
    assert out["surface_pressure_pa"]["min"] < 0 and len(images) == 1 and out["plot"].startswith("pressure on a cut")
    assert "smooth rounded shapes" in out["accuracy"]


@needs_openfoam
def test_tee_divides_a_turbulent_flow(run, doc, App, ctx, tmp_path):
    import Part

    main = Part.makeCylinder(10, 200, App.Vector(0, 0, 0), App.Vector(1, 0, 0))
    branch = Part.makeCylinder(7, 80, App.Vector(100, 0, 0), App.Vector(0, 0, 1))
    tee = part(doc, "Tee", main.fuse(branch).removeSplitter())
    assert len(tee.Shape.Solids) == 1
    ctx.state["browser_view"] = True
    kept = tmp_path / "tee-case"
    out, images = analyze(run, object="Tee", fluid="water", mesh="coarse", plot="surface_pressure", view="front",
                          inlets=[{"faces": [plane_at(tee, "x", 0)], "velocity": 1.0}],
                          outlets=[{"faces": [plane_at(tee, "x", 200)]}, {"faces": [plane_at(tee, "z", 80)]}],
                          keep_case=str(kept))
    assert out["flow_model"].startswith("turbulent") and out["reynolds"] == approx(19900, rel=0.02)
    straight, side = out["outlets"]
    assert straight["share_of_flow"] + side["share_of_flow"] == approx(1.0, abs=0.002)
    assert straight["share_of_flow"] > 0.8  # most of the water goes straight on
    assert abs(out["flow_imbalance_percent"]) < 0.5
    assert straight["flow_l_min"] + side["flow_l_min"] == approx(out["inlets"][0]["flow_l_min"], rel=0.01)
    assert out["inlets"][0]["flow_l_min"] == approx(math.pi * 0.01 ** 2 * 1.0 * 60000, rel=0.02)
    assert out["pressure_drop_pa"] > 0 and out["loss_coefficient"] > 0 and out["power_lost_w"] > 0
    assert 5 < out["mesh"]["y_plus_mean"] < 300
    assert len(images) == 1 and out["plot"] == "pressure on the walls, front view, in the attached image"
    # the case is kept for ParaView, with what was run
    assert out["case"] == str(kept)
    for name in ("log.simpleFoam", "log.snappyHexMesh", "openfillet-case.txt", "constant/polyMesh/points",
                 "system/controlDict", "0/U"):
        assert (kept / name).is_file(), name
    # and the web app's 3D view gets the pressure on the walls
    view = fem_tools.view_result(ctx)
    assert view["object"] == "Tee" and view["unit"] == "Pa" and view["triangles"] > 1000
    assert view["lo"] < view["hi"] and len(view["peak"]) == 3 and view["peak_label"].startswith("max ")


@needs_openfoam
def test_stream_direction_and_moving_ground_on_an_imported_mesh(run, doc):
    import Mesh
    import Part

    points, triangles = Part.makeBox(40, 20, 15).tessellate(0.1)
    scan = doc.addObject("Mesh::Feature", "Scan")
    scan.Mesh = Mesh.Mesh([tuple(tuple(points[i]) for i in t) for t in triangles])
    out, images = analyze(run, object="Scan", speed=0.04, direction=[0, -1, 0], ground="moving",
                          ground_clearance=5, mesh="coarse", section_normal=[0, 0, 1])
    assert out["flow_direction"] == [0.0, -1.0, 0.0] and out["ground"] == "moving, 5 mm under the part"
    assert out["flow_model"] == "laminar" and out["reynolds"] == approx(106, rel=0.02)
    assert out["frontal_area_mm2"] == approx(40 * 15, rel=0.02)  # seen along y
    assert out["drag_n"] > 0 and out["force_n"][1] == approx(-out["drag_n"])  # pushed along the stream, -Y
    assert 0.8 < out["drag_coefficient"] < 3.0
    assert len(images) == 1 and "normal [0, 0, 1]" in out["plot"]
    assert run("flow_results", object="Scan")["stale"] is False
