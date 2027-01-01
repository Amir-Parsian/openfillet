"""Flow analysis without FreeCAD or OpenFOAM: fluids, the stream's frame, the mesh plans and case
dictionaries, finding and starting OpenFOAM, reading its mesh and fields, the forces and pressures
worked out from them, the run in batches (with a stand-in for the programs) and the plots.

The real programs are driven in tests/freecad/test_cfd_freecad.py."""

import math
import os
import sys

import pytest
from pytest import approx

from openfillet.agent.toolsets import GROUPS, ON_REQUEST, group_of
from openfillet.cfd import analysis, case, fluids, geometry, openfoam, results, selfcheck
from openfillet.scene import flow_plot
from openfillet.scene.png import decode_png
from openfillet.tools import build_registry, cfd_tools
from openfillet.tools.registry import ToolError


# ----------------------------------------------------------------------
# fluids
# ----------------------------------------------------------------------

def test_air_and_water_at_room_temperature():
    air = fluids.lookup()
    assert air.name == "air" and air.gas
    assert air.density == approx(1.204, rel=2e-3) and air.viscosity == approx(1.81e-5, rel=1e-2)
    assert air.sound_speed == approx(343.0, rel=5e-3)
    water = fluids.lookup("Water", 20)
    assert water.density == approx(998.2, rel=1e-3) and water.viscosity == approx(1.002e-3, rel=1e-2)
    assert water.kinematic == approx(1.004e-6, rel=1e-2) and not water.gas


def test_temperature_changes_the_fluid_and_tables_are_checked():
    assert fluids.lookup("air", 80).density < fluids.lookup("air", 0).density
    assert fluids.lookup("air", 80).viscosity > fluids.lookup("air", 0).viscosity  # a gas thickens when hot
    assert fluids.lookup("water", 60).viscosity < 0.5 * fluids.lookup("water", 20).viscosity  # a liquid thins
    assert fluids.lookup("helium").density == approx(0.166, rel=2e-2)
    oil = fluids.lookup("hydraulic oil", 20)
    assert "viscosity" in oil.note  # the table has it at 40 degrees only
    assert fluids.lookup("hydraulic oil", 20, viscosity=0.09).note == ""


def test_other_fluids_need_density_and_viscosity():
    with pytest.raises(fluids.FluidError) as err:
        fluids.lookup("mercury")
    assert "density" in str(err.value) and "water" in str(err.value)
    custom = fluids.lookup("mercury", density=13534, viscosity=1.5e-3)
    assert custom.density == 13534 and not custom.gas
    with pytest.raises(fluids.FluidError):
        fluids.lookup("air", density=-1)
    with pytest.raises(fluids.FluidError):
        fluids.lookup("air", temperature=5000)
    assert fluids.lookup("air", density=2.0).density == 2.0
    assert "air" in fluids.names() and "water" in fluids.names()


# ----------------------------------------------------------------------
# geometry
# ----------------------------------------------------------------------

def box(lo, hi):
    """The 12 outward triangles of a box."""
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    p = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (3, 0, 4, 7)]
    return [(p[a], p[b], p[c]) for q in quads for a, b, c in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))]


def test_flow_frame_puts_x_downstream_and_z_up():
    frame = geometry.flow_frame((0, -2, 0))
    assert frame[0] == approx((0, -1, 0)) and frame[2] == approx((0, 0, 1))
    assert geometry.cross(frame[0], frame[1]) == approx(frame[2])  # right-handed
    point = (3.0, -4.0, 5.0)
    assert geometry.out_of(frame, geometry.into(frame, point)) == approx(point)
    assert geometry.into(frame, (0, -1, 0)) == approx((1, 0, 0))
    assert geometry.flow_frame((0, 0, 1))[2] == approx((0, 1, 0))  # a stream along Z: up is +Y
    tilted = geometry.flow_frame((1, 0, 0), up=(1, 0, 1))
    assert tilted[2] == approx((0, 0, 1))  # as close to up as a right angle to the stream allows
    with pytest.raises(ValueError):
        geometry.flow_frame((1, 0, 0), up=(2, 0, 0))
    with pytest.raises(ValueError):
        geometry.flow_frame((0, 0, 0))


def test_box_measures_and_its_shadow():
    cube = box((0, 0, 0), (2, 3, 4))
    assert geometry.bounds(cube) == ((0, 0, 0), (2, 3, 4))
    assert geometry.area(cube) == approx(2 * (6 + 8 + 12))
    assert geometry.enclosed_volume(cube) == approx(24)
    assert geometry.projected_area(cube, 0) == approx(12, rel=0.02)
    assert geometry.projected_area(cube, 2) == approx(6, rel=0.02)
    # seen along a diagonal a cube shows more: turned 45 degrees about z, the shadow along x is sqrt(2) wide
    frame = geometry.flow_frame((1, 1, 0))
    turned = [tuple(geometry.into(frame, p) for p in t) for t in box((0, 0, 0), (1, 1, 1))]
    assert geometry.projected_area(turned, 0) == approx(math.sqrt(2), rel=0.02)
    with pytest.raises(ValueError):
        geometry.bounds([])


def tube(radius, length, sides=48):
    """A closed cylinder along x, as triangles."""
    ring = [(radius * math.cos(2 * math.pi * k / sides), radius * math.sin(2 * math.pi * k / sides))
            for k in range(sides)]
    out = []
    for k in range(sides):
        (y0, z0), (y1, z1) = ring[k], ring[(k + 1) % sides]
        out += [((0, y0, z0), (length, y0, z0), (length, y1, z1)), ((0, y0, z0), (length, y1, z1), (0, y1, z1)),
                ((0, 0, 0), (0, y1, z1), (0, y0, z0)), ((length, 0, 0), (length, y0, z0), (length, y1, z1))]
    return out


def test_share_of_a_surface_that_is_smoothly_curved():
    assert geometry.curved_share(box((0, 0, 0), (2, 1, 1))) == 0.0  # flat faces and sharp edges only
    rod = tube(0.5, 4.0)
    side, ends = 2 * math.pi * 0.5 * 4.0, 2 * math.pi * 0.5 ** 2
    assert geometry.curved_share(rod) == approx(side / (side + ends), rel=0.01)
    assert geometry.curved_share(tube(0.5, 4.0, sides=6)) == 0.0  # a hexagonal bar has sharp edges
    # the mesher still gets the rod's two rims, and nothing along its side
    points, edges = geometry.feature_edges(rod)
    assert len(edges) == 2 * 48 and {round(p[0], 9) for p in points} == {0.0, 4.0}


def test_stl_and_sharp_edges_for_the_mesher():
    cube = box((0, 0, 0), (1, 1, 1))
    text = geometry.stl_text({"wall": cube[2:], "inlet_1": cube[:2]})
    assert text.startswith("solid wall\n") and "\nendsolid wall\nsolid inlet_1\n" in text
    assert text.endswith("endsolid inlet_1\n")
    assert text.count("facet normal") == 12 and "vertex 1.000000000e+00" in text
    points, edges = geometry.feature_edges(cube)
    assert len(points) == 8 and len(edges) == 12  # the cube's corners and edges, not the triangles' diagonals
    # two coplanar squares: no sharp edge between them, unless they are different regions
    floor = [((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 0, 0), (1, 1, 0), (0, 1, 0)),
             ((1, 0, 0), (2, 0, 0), (2, 1, 0)), ((1, 0, 0), (2, 1, 0), (1, 1, 0))]
    assert len(geometry.feature_edges(floor)[1]) == 6  # the outline only
    assert len(geometry.feature_edges(floor, groups=[0, 0, 1, 1])[1]) == 7  # and the border between regions
    emesh = geometry.emesh_text(points, edges)
    assert "featureEdgeMesh" in emesh and "\n8\n(" in emesh and "\n12\n(" in emesh


# ----------------------------------------------------------------------
# mesh plans and the case's dictionaries
# ----------------------------------------------------------------------

AIR = fluids.lookup("air")
WATER = fluids.lookup("water")


def around_setup(fineness="coarse", ground="none", clearance=0.0, turbulent=True, speed=10.0):
    plan = case.plan_tunnel((0, 0, 0), (0.1, 0.1, 0.1), 0.06, 0.001, case.FINENESS[fineness], ground, clearance)
    return case.Setup(case.AROUND, AIR, turbulent, plan, speed, 0.1, ground)


def pipe_openings(flow=1e-4):
    return [case.Opening("inlet_1", "inlet", 3.1416e-4, (0, 0, 0), (-1, 0, 0), flow, None, (3,)),
            case.Opening("outlet_1", "outlet", 3.1416e-4, (0.4, 0, 0), (1, 0, 0), None, 0.0, (2,))]


def through_setup(turbulent=False, openings=None):
    openings = pipe_openings() if openings is None else openings
    volume, area = 3.1416e-4 * 0.4, 2 * 3.1416e-4 + math.pi * 0.02 * 0.4
    plan = case.plan_passage((0, -0.01, -0.01), (0.4, 0.01, 0.01), area, volume, openings, case.FINENESS["coarse"],
                             (0.2, 0.0, 0.0))
    return case.Setup(case.THROUGH, WATER, turbulent, plan, 0.3, 0.02, "none", openings)


def test_laminar_or_turbulent_by_reynolds_number():
    assert not case.turbulent_flow(2000, case.THROUGH) and case.turbulent_flow(4000, case.THROUGH)
    assert not case.turbulent_flow(500, case.AROUND) and case.turbulent_flow(5000, case.AROUND)


def test_tunnel_reaches_far_around_the_part_and_refines_towards_it():
    plan = around_setup().mesh
    assert plan.cell == approx(0.05)  # half the part's size
    assert plan.lo[0] < -0.5 and plan.hi[0] > 1.3 and plan.lo[2] < -0.5 and plan.hi[1] > 0.6
    for k in range(3):  # whole cells
        assert (plan.hi[k] - plan.lo[k]) / plan.cell == approx(plan.divisions[k])
    assert plan.levels[case.PART] == (4, 4) and plan.surface_cell == approx(0.1 / 32)
    assert [b[2] for b in plan.boxes] == [1, 2]
    assert plan.lo[0] < plan.location[0] < plan.hi[0]  # the mesh keeps the side this point is on
    assert not 0 <= plan.location[2] <= 0.1  # which is outside the part
    assert 20000 < plan.estimated_cells < case.FINENESS["coarse"].max_cells
    finer = around_setup("medium").mesh
    assert finer.surface_cell == approx(plan.surface_cell / 2) and finer.estimated_cells > plan.estimated_cells


def test_thin_parts_get_smaller_cells_and_the_cell_limit_larger_ones():
    plate = case.plan_tunnel((0, 0, 0), (0.1, 0.1, 0.002), 0.0208, 2e-5, case.FINENESS["coarse"])
    assert plate.surface_cell < 0.1 / 32  # at least three cells through 2 mm, as far as two more levels go
    tight = case.Fineness("tight", 128, 24, 30000, 400, 60.0, 60.0)
    limited = case.plan_tunnel((0, 0, 0), (0.1, 0.1, 0.1), 0.06, 0.001, tight)
    assert limited.coarsened and limited.surface_cell > 0.1 / 128
    with pytest.raises(ValueError):
        case.plan_tunnel((0, 0, 0), (0, 0, 0), 0, 0, case.FINENESS["coarse"])


def test_ground_is_the_tunnel_floor():
    standing = around_setup(ground="fixed").mesh
    assert 0 < standing.lo[2] < 0.002  # cuts just into the part, so no sliver of air is left under it
    lifted = around_setup(ground="moving", clearance=0.02).mesh
    assert lifted.lo[2] == approx(-0.02)
    setup = around_setup(ground="moving", clearance=0.02)
    assert setup.patches()["ground"] == "moving" and around_setup(ground="fixed").patches()["ground"] == "wall"
    assert "ground" not in around_setup().patches()
    assert "ground { type wall;" in case.block_mesh_dict(setup.mesh, case.AROUND, "moving")
    assert "ground" not in case.block_mesh_dict(around_setup().mesh, case.AROUND)


def test_passage_cells_follow_its_hydraulic_diameter_and_small_openings_are_refined():
    setup = through_setup()
    plan = setup.mesh
    hydraulic = 4 * (3.1416e-4 * 0.4) / (2 * 3.1416e-4 + math.pi * 0.02 * 0.4)
    assert plan.cell == approx(hydraulic / 10) and plan.location == (0.2, 0.0, 0.0)
    assert plan.levels[case.WALL] == (0, 1) and plan.levels["inlet_1"] == (0, 0)
    small = [case.Opening("inlet_1", "inlet", 3e-6, (0, 0, 0), (-1, 0, 0), 1e-6),
             case.Opening("outlet_1", "outlet", 3.1416e-4, (0.4, 0, 0), (1, 0, 0), None, 0.0)]
    plan = through_setup(openings=small).mesh
    assert small[0].level == 3 and plan.levels["inlet_1"] == (3, 3) and plan.feature_level == 3
    with pytest.raises(ValueError):
        case.plan_passage((0, 0, 0), (1, 1, 1), 0.0, 1.0, [], case.FINENESS["coarse"], (0.5, 0.5, 0.5))


def test_dictionary_writer():
    text = case.render({"a": 1, "b": 2.5, "c": True, "d": (1, 2.0, 3), "e": {"f": "word"},
                        "g": [{"h": 1}, {"h": 2}], "i": case.Raw("as (it) is")})
    assert "a 1;" in text and "b 2.5;" in text and "c true;" in text and "d (1 2 3);" in text
    assert "e\n{\n    f word;\n}" in text and "i as (it) is;" in text
    assert text.count("h ") == 2 and "g\n(\n" in text
    head = case.foam_file("dictionary", "controlDict", {"x": 1}, "system")
    assert head.startswith("FoamFile\n{") and "object controlDict;" in head and 'location "system";' in head
    with pytest.raises(TypeError):
        case.render({"bad": object()})


def test_case_of_a_part_in_a_stream():
    setup = around_setup()
    files = case.case_files(setup, 50)
    assert set(files) == {"system/blockMeshDict", "system/snappyHexMeshDict", "system/controlDict",
                          "system/fvSchemes", "system/fvSolution", "constant/transportProperties",
                          "constant/turbulenceProperties", "0/U", "0/p", "0/k", "0/omega", "0/nut"}
    assert "hex (0 1 2 3 4 5 6 7) (%d %d %d)" % setup.mesh.divisions in files["system/blockMeshDict"]
    snappy = files["system/snappyHexMeshDict"]
    assert "part.stl" in snappy and "level (4 4);" in snappy and "box2" in snappy and '"part.eMesh"' in snappy
    assert "locationInMesh (%.9g" % setup.mesh.location[0] in snappy
    velocity = files["0/U"]
    assert "internalField uniform (10 0 0);" in velocity and "type noSlip;" in velocity and "type slip;" in velocity
    assert "nutUSpaldingWallFunction" in files["0/nut"] and "omegaWallFunction" in files["0/omega"]
    assert "kOmegaSST" in files["constant/turbulenceProperties"]
    assert "nu %.9g;" % AIR.kinematic in files["constant/transportProperties"]
    control = files["system/controlDict"]
    assert "endTime 50;" in control and "startFrom latestTime;" in control and "functions" not in control
    laminar = case.case_files(around_setup(turbulent=False), 50)
    assert "0/k" not in laminar and "simulationType laminar;" in laminar["constant/turbulenceProperties"]
    moving = case.fields(around_setup(ground="moving", clearance=0.01))["0/U"]
    assert moving.count("type fixedValue;") == 2  # the inlet, and the ground moving with the stream


def test_case_of_a_passage_has_flow_rate_inlets_and_pressure_outlets():
    setup = through_setup(turbulent=True)
    setup.openings[1].pressure = 2000.0
    files = case.case_files(setup, 100)
    velocity, pressure = files["0/U"], files["0/p"]
    assert "type flowRateInletVelocity;" in velocity and "volumetricFlowRate 0.0001;" in velocity
    assert "type inletOutlet;" in velocity
    assert "value uniform %.9g;" % (2000.0 / WATER.density) in pressure  # the solver's pressure is p / rho
    assert "turbulentMixingLengthFrequencyInlet" in files["0/omega"]
    snappy = files["system/snappyHexMeshDict"]
    assert "inlet_1" in snappy and "outlet_1" in snappy and "type patch;" in snappy and "wall" in snappy
    assert "outside { type patch;" in files["system/blockMeshDict"]
    assert setup.patches() == {"outside": "unused", "wall": "wall", "inlet_1": "inlet", "outlet_1": "outlet"}
    setup.openings[0].flow_rate = None
    with pytest.raises(ValueError):
        case.fields(setup)


def test_solver_settings_keep_the_velocity_gradient():
    # conda-forge's openfoam 2412 computes the viscous forces wrongly unless the solver keeps the velocity
    # gradient instead of working it out again as a temporary (see case.fv_solution)
    settings = case.fv_solution()
    assert settings.endswith("cache\n{\n    grad(U) ;\n}\n")
    assert "grad(U) cellLimited Gauss linear 1;" in case.fv_schemes(False)  # the gradient the momentum terms name
    # every case is solved with them: a part in a stream, a passage, and the check of an installation's solver
    for files in (case.case_files(around_setup(), 50), case.case_files(through_setup(), 50), selfcheck.case_files()):
        assert files["system/fvSolution"] == settings


# ----------------------------------------------------------------------
# finding and starting OpenFOAM
# ----------------------------------------------------------------------

def finder(files=(), dirs=(), path=None, env=None, windows=False, globs=None):
    files, dirs = set(files), set(dirs)

    def which(name):
        return (path or {}).get(name)

    def glob(pattern):
        return (globs or {}).get(pattern, [])

    return openfoam.find(environ=env or {}, which=which, glob=glob, isfile=files.__contains__,
                         isdir=dirs.__contains__, listdir=lambda d: [os.path.basename(f) for f in files
                                                                    if os.path.dirname(f) == d],
                         windows=windows, home="/home/me")


@pytest.mark.skipif(os.name == "nt", reason="POSIX paths")
def test_find_openfoam_installations():
    bash = {"bash": "/bin/bash"}
    assert finder() is None
    # a terminal that has OpenFOAM's environment: the solver is on the PATH
    found = finder(path=dict(bash, simpleFoam="/opt/of/bin/simpleFoam"), env={"WM_PROJECT_DIR": "/opt/of"})
    assert found == openfoam.Install("direct", "/opt/of/bin")
    # Debian and Ubuntu's package: on the PATH, but the programs still need the environment script
    found = finder(files=["/usr/share/openfoam/etc/bashrc"], path=dict(bash, simpleFoam="/usr/bin/simpleFoam"))
    assert found == openfoam.Install("bashrc", "/usr/share/openfoam/etc/bashrc", shell="/bin/bash")
    # openfoam.com's packages bring a launcher
    found = finder(files=["/usr/bin/openfoam2312", "/usr/bin/openfoam2412"], dirs=["/usr/bin"], path=bash,
                   env={"PATH": "/usr/bin"})
    assert found == openfoam.Install("launcher", "/usr/bin/openfoam2412")
    # conda-forge's package: programs and settings side by side in the environment's folder. Its etc/bashrc
    # is not used (it names the folder the package was built in); the programs get WM_PROJECT_DIR instead
    conda = ["/env/bin/simpleFoam", "/env/etc/controlDict", "/env/etc/bashrc"]
    beside = openfoam.Install("direct", "/env/bin", script="/env")
    assert finder(files=conda, dirs=["/env"], path=bash, env={openfoam.ENV_VAR: "/env"}) == beside
    assert finder(files=conda, path=dict(bash, simpleFoam="/env/bin/simpleFoam")) == beside
    activated = finder(files=conda, path=dict(bash, simpleFoam="/env/bin/simpleFoam"), env={"WM_PROJECT_DIR": "/env"})
    assert activated == openfoam.Install("direct", "/env/bin")  # the environment is there already
    assert openfoam.command(beside, "blockMesh", [], "/case") == ["/env/bin/blockMesh", "-case", "/case"]
    env = openfoam.environment(beside, {"PATH": "/usr/bin", "WM_PROJECT_DIR": "/another"})
    assert env == {"PATH": "/usr/bin", "WM_PROJECT_DIR": "/env", "FOAM_ETC": os.path.join("/env", "etc")}
    assert openfoam.environment(activated, {"WM_PROJECT_DIR": "/env"}) == {"WM_PROJECT_DIR": "/env"}
    script = openfoam.Install("bashrc", "/usr/share/openfoam/etc/bashrc", shell="/bin/bash")
    assert openfoam.environment(script, {"PATH": "/usr/bin"}) == {"PATH": "/usr/bin"}
    # Homebrew's launcher, also when the application was started from the desktop without its folder on the PATH
    found = finder(files=["/opt/homebrew/bin/openfoam"], dirs=["/opt/homebrew/bin", "/usr/bin"], path=bash,
                   env={"PATH": "/usr/bin"})
    assert found == openfoam.Install("launcher", "/opt/homebrew/bin/openfoam")
    assert finder(files=["/opt/homebrew/bin/openfoam"], dirs=["/opt/homebrew/bin"], windows=True) is None
    # an installation in a usual place, the newest
    found = finder(files=["/usr/lib/openfoam/openfoam2206/etc/bashrc", "/usr/lib/openfoam/openfoam2412/etc/bashrc"],
                   path=bash, globs={"/usr/lib/openfoam/openfoam*": ["/usr/lib/openfoam/openfoam2206",
                                                                     "/usr/lib/openfoam/openfoam2412"]})
    assert found == openfoam.Install("bashrc", "/usr/lib/openfoam/openfoam2412/etc/bashrc", shell="/bin/bash")


@pytest.mark.skipif(os.name == "nt", reason="POSIX paths")
def test_the_environment_variable_chooses_the_installation():
    bash = {"bash": "/bin/bash", "simpleFoam": "/usr/bin/simpleFoam"}
    env = {openfoam.ENV_VAR: "/data/OpenFOAM-v2406"}
    found = finder(files=["/data/OpenFOAM-v2406/etc/bashrc"], dirs=["/data/OpenFOAM-v2406"], path=bash, env=env)
    assert found == openfoam.Install("bashrc", "/data/OpenFOAM-v2406/etc/bashrc", shell="/bin/bash")
    assert finder(path=bash, env=env) is None  # set but wrong: say so rather than use another one
    found = finder(files=["/data/bin/simpleFoam"], dirs=["/data"], path=bash, env={openfoam.ENV_VAR: "/data"})
    assert found == openfoam.Install("direct", "/data/bin")
    found = finder(files=["/data/run-openfoam"], path=bash, env={openfoam.ENV_VAR: "/data/run-openfoam"})
    assert found == openfoam.Install("launcher", "/data/run-openfoam")


def test_command_lines_never_put_arguments_through_a_shell():
    case_dir = "/tmp/my case"
    direct = openfoam.command(openfoam.Install("direct", "/opt/of/bin"), "blockMesh", [], case_dir)
    assert direct[0].replace("\\", "/").startswith("/opt/of/bin/blockMesh") and direct[-2:] == ["-case", case_dir]
    launcher = openfoam.command(openfoam.Install("launcher", "/usr/bin/openfoam2412"), "snappyHexMesh",
                                ["-overwrite"], case_dir)
    assert launcher == ["/usr/bin/openfoam2412", "snappyHexMesh", "-overwrite", "-case", case_dir]
    sourced = openfoam.command(openfoam.Install("bashrc", "/opt/of/etc/bashrc", shell="/bin/bash"), "simpleFoam",
                               [], case_dir)
    assert sourced[:2] == ["/bin/bash", "-c"] and sourced[3:] == ["openfoam", "/opt/of/etc/bashrc", "simpleFoam",
                                                                 "-case", case_dir]
    assert case_dir not in sourced[2] and "simpleFoam" not in sourced[2]  # the script only names its parameters
    msys = openfoam.command(openfoam.Install("msys", r"C:\of\msys64\usr\bin\bash.exe", "$HOME/OpenFOAM/OpenFOAM-v2412"
                                             "/etc/bashrc"), "checkMesh", [], r"C:\Users\me\AppData\case")
    assert msys[1] == "--login" and msys[-2:] == ["-case", "/c/Users/me/AppData/case"]
    assert openfoam.msys_path(r"D:\a b\c") == "/d/a b/c" and openfoam.msys_path("/already/posix") == "/already/posix"
    for bad in ("simpleFoam; rm x", "../simpleFoam", "", "-help"):
        with pytest.raises(openfoam.FoamError):
            openfoam.command(openfoam.Install("direct", "/opt/of/bin"), bad, [], case_dir)


def test_windows_build_is_found_under_program_files():
    root = os.path.join(r"C:\Program Files", "ESI-OpenCFD", "OpenFOAM", "v2412")
    shell = os.path.join(root, "msys64", "usr", "bin", "bash.exe")
    pattern = os.path.join(r"C:\Program Files", "ESI-OpenCFD", "OpenFOAM", "v*")
    found = finder(files=[shell], windows=True, globs={pattern: [root]})
    assert found is not None and found.how == "msys" and found.path == shell
    assert found.script == "$HOME/OpenFOAM/OpenFOAM-v2412/etc/bashrc"


BANNER = """/*---------------------------------------------------------------------------*\\
| =========                 |                                                 |
| \\\\      /  F ield         | OpenFOAM: The Open Source CFD Toolbox           |
|  \\\\    /   O peration     | Version:  %s                                   |
|   \\\\  /    A nd           | Website:  www.%s                      |
\\*---------------------------------------------------------------------------*/
Build  : _%s OPENFOAM=%s
"""


def test_release_check():
    assert openfoam.check_release(BANNER % ("v2412", "openfoam.com", "x", "2412")) == "v2412"
    assert openfoam.check_release(BANNER % ("", "openfoam.com", "x", "1912")) == "v1912"  # Debian's empty line
    assert openfoam.check_release("") == ""  # nothing to go by: let the run show
    with pytest.raises(openfoam.FoamError) as err:
        openfoam.check_release(BANNER % ("11", "openfoam.org", "x", "11"))
    assert "openfoam.com" in str(err.value) and openfoam.ENV_VAR in str(err.value)
    with pytest.raises(openfoam.FoamError) as err:
        openfoam.check_release(BANNER % ("v1806", "openfoam.com", "x", "1806"))
    assert "too old" in str(err.value)


def test_fatal_errors_are_read_from_the_output():
    output = ("Create mesh\n\n--> FOAM FATAL IO ERROR: \nkeyword div(phi,U) is undefined in dictionary\n"
              "\"system/fvSchemes\"\n\nfile: system/fvSchemes from line 20\n\n    From function x\nFOAM exiting\n")
    assert openfoam.fatal(output).startswith("keyword div(phi,U) is undefined")
    assert openfoam.fatal("End\n") == ""
    assert "apt install openfoam" in openfoam.INSTALL_HELP and openfoam.ENV_VAR in openfoam.INSTALL_HELP
    assert "conda create -n openfoam -c conda-forge openfoam" in openfoam.INSTALL_HELP  # passes the check now
    assert "%" not in openfoam.INSTALL_HELP


def python(code):
    return [sys.executable, "-c", code]


def test_run_reports_output_failures_timeouts_and_stops(tmp_path):
    folder = str(tmp_path)
    text, seconds = openfoam.run(python("print('Mesh OK')"), folder, "checkMesh", 30)
    assert "Mesh OK" in text and seconds >= 0
    assert "Mesh OK" in (tmp_path / "log.checkMesh").read_text()
    assert "Mesh OK" in openfoam.head(folder, "checkMesh") and openfoam.head(folder, "nothing") == ""
    with pytest.raises(openfoam.FoamError) as err:
        openfoam.run(python("import sys; print('no such patch'); sys.exit(3)"), folder, "simpleFoam", 30)
    assert "exit code 3" in str(err.value) and "no such patch" in str(err.value)
    with pytest.raises(openfoam.FoamError) as err:  # OpenFOAM can exit 0 after a fatal error in a utility
        openfoam.run(python("print('--> FOAM FATAL ERROR: \\nbad cells\\n\\nFOAM exiting')"), folder, "blockMesh", 30)
    assert "bad cells" in str(err.value)
    with pytest.raises(openfoam.FoamError) as err:
        openfoam.run(python("import time; time.sleep(30)"), folder, "simpleFoam", 0.3, poll=0.05)
    assert "took longer" in str(err.value)
    with pytest.raises(openfoam.Stopped):
        openfoam.run(python("import time; time.sleep(30)"), folder, "simpleFoam", 30, cancelled=lambda: True,
                     poll=0.05)
    with pytest.raises(openfoam.FoamError) as err:
        openfoam.run([os.path.join(folder, "no-such-program")], folder, "blockMesh", 5)
    assert "could not start" in str(err.value)
    env = openfoam.clean_env({"PATH": "/bin"})
    assert env["FOAM_SIGFPE"] == "1" and env["PATH"] == "/bin"


# ----------------------------------------------------------------------
# a small mesh and fields, in OpenFOAM's text format
# ----------------------------------------------------------------------

HEADER = "FoamFile\n{\n    version 2.0;\n    format ascii;\n    class %s;\n    object %s;\n}\n// comment\n\n"


class Channel:
    """A box of nx x ny x nz hex cells along x, as OpenFOAM writes a mesh: the ends are ``low`` and
    ``high`` (an inlet and an outlet), the four sides one wall patch."""

    def __init__(self, n=(4, 2, 2), size=(0.4, 0.02, 0.02), names=("inlet_1", "outlet_1", "wall")):
        self.n, self.size, self.names = n, size, names
        nx, ny, nz = n
        self.d = (size[0] / nx, size[1] / ny, size[2] / nz)

        def pid(i, j, k):
            return i + (nx + 1) * (j + (ny + 1) * k)

        def cid(i, j, k):
            return i + nx * (j + ny * k)

        self.cid = cid
        self.points = [(i * self.d[0], j * self.d[1], k * self.d[2])
                       for k in range(nz + 1) for j in range(ny + 1) for i in range(nx + 1)]

        def xface(i, j, k):
            return (pid(i, j, k), pid(i, j + 1, k), pid(i, j + 1, k + 1), pid(i, j, k + 1))

        def yface(i, j, k):
            return (pid(i, j, k), pid(i, j, k + 1), pid(i + 1, j, k + 1), pid(i + 1, j, k))

        def zface(i, j, k):
            return (pid(i, j, k), pid(i + 1, j, k), pid(i + 1, j + 1, k), pid(i, j + 1, k))

        inner = []  # (owner, neighbour, face)
        for k in range(nz):
            for j in range(ny):
                for i in range(nx):
                    if i + 1 < nx:
                        inner.append((cid(i, j, k), cid(i + 1, j, k), xface(i + 1, j, k)))
                    if j + 1 < ny:
                        inner.append((cid(i, j, k), cid(i, j + 1, k), yface(i, j + 1, k)))
                    if k + 1 < nz:
                        inner.append((cid(i, j, k), cid(i, j, k + 1), zface(i, j, k + 1)))
        low = [(cid(0, j, k), xface(0, j, k)[::-1]) for k in range(nz) for j in range(ny)]
        high = [(cid(nx - 1, j, k), xface(nx, j, k)) for k in range(nz) for j in range(ny)]
        sides = [(cid(i, 0, k), yface(i, 0, k)[::-1]) for k in range(nz) for i in range(nx)]
        sides += [(cid(i, ny - 1, k), yface(i, ny, k)) for k in range(nz) for i in range(nx)]
        sides += [(cid(i, j, 0), zface(i, j, 0)[::-1]) for j in range(ny) for i in range(nx)]
        sides += [(cid(i, j, nz - 1), zface(i, j, nz)) for j in range(ny) for i in range(nx)]
        self.inner, self.groups = inner, [low, high, sides]
        self.cells = nx * ny * nz

    def write_mesh(self, folder, empty_patch=None):
        mesh = os.path.join(folder, "constant", "polyMesh")
        os.makedirs(mesh, exist_ok=True)
        faces = [f for _o, _n, f in self.inner] + [f for g in self.groups for _o, f in g]
        owner = [o for o, _n, _f in self.inner] + [o for g in self.groups for o, _f in g]

        def put(name, cls, lines):
            with open(os.path.join(mesh, name), "w") as fh:
                fh.write(HEADER % (cls, name) + "%d\n(\n%s\n)\n" % (len(lines), "\n".join(lines)))

        put("points", "vectorField", ["(%r %r %r)" % p for p in self.points])
        put("faces", "faceList", ["4(%d %d %d %d)" % f for f in faces])
        put("owner", "labelList", ["%d" % o for o in owner])
        put("neighbour", "labelList", ["%d" % n for _o, n, _f in self.inner])
        start, blocks = len(self.inner), []
        for name, group in zip(self.names, self.groups):
            blocks.append("    %s\n    {\n        type            %s;\n        inGroups        1(wall);\n"
                          "        nFaces          %d;\n        startFace       %d;\n    }"
                          % (name, "wall" if name in ("wall", "part") else "patch", len(group), start))
            start += len(group)
        if empty_patch:
            blocks.append("    %s\n    {\n        type patch;\n        nFaces 0;\n        startFace %d;\n    }"
                          % (empty_patch, start))
        with open(os.path.join(mesh, "boundary"), "w") as fh:
            fh.write(HEADER % ("polyBoundaryMesh", "boundary") + "%d\n(\n%s\n)\n" % (len(blocks), "\n".join(blocks)))

    def write_fields(self, folder, time, speed=0.5, pressure=lambda x: 0.0, nut=None):
        """A plug flow along x at ``speed`` with the kinematic pressure ``pressure(x)`` in the cells."""
        where = os.path.join(folder, time)
        os.makedirs(where, exist_ok=True)
        nx, ny, nz = self.n
        area = self.d[1] * self.d[2]
        centres = [((i + 0.5) * self.d[0]) for _k in range(nz) for _j in range(ny) for i in range(nx)]

        def field(name, cls, internal, patches):
            body = "".join("    %s\n    {\n%s    }\n" % (n, "".join("        %s;\n" % line for line in lines))
                           for n, lines in patches.items())
            with open(os.path.join(where, name), "w") as fh:
                fh.write(HEADER % (cls, name) + "dimensions      [0 2 -2 0 0 0 0];\n\ninternalField   %s;\n\n"
                         "boundaryField\n{\n%s}\n" % (internal, body))

        low, high, wall = self.names
        values = "\n".join("%r" % pressure(x) for x in centres)
        field("p", "volScalarField", "nonuniform List<scalar> \n%d\n(\n%s\n)\n" % (self.cells, values),
              {low: ["type zeroGradient"], high: ["type fixedValue", "value uniform 0"], wall: ["type zeroGradient"]})
        field("U", "volVectorField", "uniform (%r 0 0)" % speed,
              {low: ["type fixedValue", "value uniform (%r 0 0)" % speed],
               high: ["type inletOutlet", "inletValue uniform (0 0 0)",
                      "value nonuniform List<vector> %d(%s)" % (ny * nz, " ".join(["(%r 0 0)" % speed] * (ny * nz)))],
               wall: ["type noSlip"]})
        inner = " ".join("%r" % (speed * area if self.points[f[0]][0] == self.points[f[2]][0] else 0.0)
                         for _o, _n, f in self.inner)  # only the faces across x carry flow
        field("phi", "surfaceScalarField", "nonuniform List<scalar> %d(%s)" % (len(self.inner), inner),
              {low: ["type calculated", "value uniform %r" % (-speed * area)],
               high: ["type calculated", "value nonuniform List<scalar> %d{%r}" % (ny * nz, speed * area)],
               wall: ["type calculated", "value uniform 0"]})
        if nut is not None:
            field("nut", "volScalarField", "uniform 0",
                  {low: ["type calculated", "value uniform 0"], high: ["type calculated", "value uniform 0"],
                   wall: ["type nutUSpaldingWallFunction", "value uniform %r" % nut]})


def test_reading_a_mesh(tmp_path):
    channel = Channel()
    channel.write_mesh(str(tmp_path), empty_patch="outside")
    mesh = results.read_mesh(str(tmp_path))
    assert mesh.cells == 16 and len(mesh.points) == 3 * 45 and len(mesh.faces) == len(mesh.owner)
    assert len(mesh.neighbour) == len(channel.inner)
    assert mesh.patches["inlet_1"].size == 4 and mesh.patches["wall"].size == 32 and mesh.patches["wall"].kind == "wall"
    assert mesh.patches["outside"].size == 0 and mesh.patches["inlet_1"].kind == "patch"
    assert len(mesh.patch_faces(["inlet_1", "outlet_1", "nothing"])) == 8
    assert list(mesh.faces[0]) == list(channel.inner[0][2]) and len(list(mesh.faces)) == len(mesh.faces)
    assert mesh.point(1) == approx((0.1, 0.0, 0.0))
    # every face's area vector points out of its owner; the faces of a cell close it
    centre, area = results.face_geometry(mesh, mesh.patches["inlet_1"].start)
    assert area == approx((-1e-4, 0, 0)) and centre == approx((0.0, 0.005, 0.005))
    total = [0.0, 0.0, 0.0]
    for f, owner in enumerate(mesh.owner):
        if owner == 5:
            total = [t + a for t, a in zip(total, results.face_geometry(mesh, f)[1])]
    for f, neighbour in enumerate(mesh.neighbour):
        if neighbour == 5:
            total = [t - a for t, a in zip(total, results.face_geometry(mesh, f)[1])]
    assert total == approx([0, 0, 0], abs=1e-15)
    centres = results.cell_centres(mesh, [0, 5])
    assert centres[0] == approx((0.05, 0.005, 0.005)) and centres[5] == approx((0.15, 0.015, 0.005))
    with pytest.raises(results.ResultError):
        results.read_mesh(str(tmp_path / "nowhere"))


def test_reading_fields(tmp_path):
    channel = Channel()
    channel.write_mesh(str(tmp_path))
    channel.write_fields(str(tmp_path), "50", speed=0.5, pressure=lambda x: 2.0 - 5.0 * x, nut=1e-5)
    (tmp_path / "0").mkdir()
    (tmp_path / "system").mkdir()
    assert [name for _t, name in results.time_folders(str(tmp_path))] == ["0", "50"]
    fields = results.read_time(str(tmp_path), "50", analysis.FIELDS)
    assert set(fields) == {"p", "U", "phi", "nut"}
    p, u, phi = fields["p"], fields["U"], fields["phi"]
    assert p.width == 1 and len(p.internal) == 16 and p.cell(0) == approx(1.75) and p.cell(3) == approx(0.25)
    assert u.width == 3 and u.uniform == (0.5, 0.0, 0.0) and u.cell(7) == (0.5, 0.0, 0.0)
    mesh = results.read_mesh(str(tmp_path))
    inlet, outlet, wall = (mesh.patches[n] for n in ("inlet_1", "outlet_1", "wall"))
    assert p.on_patch(inlet, 0) is None and p.on_patch(outlet, 3) == 0.0  # zero gradient: the cell's value
    assert u.on_patch(inlet, 2) == (0.5, 0.0, 0.0) and u.on_patch(outlet, 3) == approx((0.5, 0, 0))
    assert u.on_patch(wall, 0) is None
    assert phi.on_patch(inlet, 0) == approx(-0.5e-4)
    assert phi.on_patch(outlet, 3) == approx(0.5e-4)  # written short, as 4{5e-05}: four equal values
    short = results.read_field("internalField   nonuniform List<vector> 3{(1 0 2)};\nboundaryField\n{\n}\n")
    assert short.width == 3 and short.cell(2) == (1.0, 0.0, 2.0)
    assert list(results.read_labels(HEADER % ("labelList", "owner") + "5{0}\n")) == [0, 0, 0, 0, 0]
    with pytest.raises(results.ResultError):  # anything unexpected is an error, not a wrong number
        results.read_labels("3\n(\n0\n2{1}\n)\n")
    assert fields["nut"].on_patch(wall, 5) == 1e-5
    assert results.speed_range(u) == (0.5, 0)
    with pytest.raises(results.ResultError):
        results.read_field("FoamFile\n{\n}\nnothing here\n")


def test_force_on_the_walls_is_pressure_plus_shear(tmp_path):
    channel = Channel()
    channel.write_mesh(str(tmp_path))
    channel.write_fields(str(tmp_path), "50", speed=0.5, pressure=lambda x: 2.0 - 5.0 * x)
    mesh = results.read_mesh(str(tmp_path))
    fields = results.read_time(str(tmp_path), "50", analysis.FIELDS)
    rho, mu = 1000.0, 1e-3
    loads = results.wall_loads(mesh, fields, ["wall"], rho, mu)
    # the cell centres are 5 mm from the walls: shear = mu x 0.5 / 0.005 on 0.032 m^2 of wall, along the flow
    assert loads.area == approx(4 * 0.4 * 0.02) and len(loads.faces) == 32
    assert loads.viscous == approx((mu * 0.5 / 0.005 * 0.032, 0, 0), abs=1e-12)
    assert loads.pressure == approx((0, 0, 0), abs=1e-9)  # opposite walls cancel
    assert loads.total == approx(loads.viscous, abs=1e-9)
    assert max(loads.pressures) == approx(rho * 1.75) and min(loads.shear) == approx(0.1)
    assert loads.y_plus_mean == approx(0.005 * math.sqrt(0.1 / rho) / (mu / rho))
    # the eddy viscosity the wall function puts on the faces adds to the fluid's own
    channel.write_fields(str(tmp_path), "100", speed=0.5, nut=3e-6)
    turbulent = results.wall_loads(mesh, results.read_time(str(tmp_path), "100", analysis.FIELDS), ["wall"], rho, mu)
    assert turbulent.viscous[0] == approx(4 * loads.viscous[0])
    # one wall alone feels the pressure on it, and a moment about a point off it
    lid = Channel(names=("low", "high", "part"))
    lid.groups[2] = lid.groups[2][-8:]  # the top (z = 0.02) only
    lid.write_mesh(str(tmp_path / "lid"))
    lid.write_fields(str(tmp_path / "lid"), "50", speed=0.0, pressure=lambda x: 3.0)
    top = results.wall_loads(results.read_mesh(str(tmp_path / "lid")),
                             results.read_time(str(tmp_path / "lid"), "50", analysis.FIELDS), ["part"], 2.0, mu,
                             about=(0.2, 0.01, 0.0))
    assert top.total == approx((0, 0, 2.0 * 3.0 * 0.4 * 0.02), abs=1e-12) and top.moment == approx((0, 0, 0), abs=1e-12)


def test_flow_and_pressure_at_the_openings(tmp_path):
    channel = Channel()
    channel.write_mesh(str(tmp_path))
    channel.write_fields(str(tmp_path), "50", speed=0.5, pressure=lambda x: 2.0 - 5.0 * x)
    mesh = results.read_mesh(str(tmp_path))
    fields = results.read_time(str(tmp_path), "50", analysis.FIELDS)
    inlet = results.opening_flow(mesh, fields, "inlet_1", 1000.0)
    outlet = results.opening_flow(mesh, fields, "outlet_1", 1000.0)
    assert inlet.area == approx(4e-4) and inlet.flow == approx(-2e-4) and inlet.speed == approx(0.5)
    assert inlet.pressure == approx(1750.0) and inlet.total_pressure(1000.0) == approx(1750.0 + 125.0)
    assert outlet.flow == approx(2e-4) and outlet.pressure == 0.0 and outlet.backflow == 0.0
    assert results.opening_flow(mesh, fields, "missing", 1000.0).faces == 0
    # fluid coming back in through part of an outlet
    fields["phi"].boundary["outlet_1"] = [1e-4, 1e-4, 1e-4, -0.5e-4]
    mixed = results.opening_flow(mesh, fields, "outlet_1", 1000.0)
    assert mixed.flow == approx(2.5e-4) and mixed.backflow == approx(0.5e-4)


def test_settled_means_the_last_samples_agree():
    assert results.steadiness([5.0, 2.0, 1.004, 1.0, 1.002], 1.0)["steady"]
    varying = results.steadiness([1.0, 1.1, 0.95, 1.08], 1.0)
    assert not varying["steady"] and varying["spread"] == approx(0.15 / ((1.1 + 0.95 + 1.08) / 3))
    assert not results.steadiness([1.0, 1.0], 1.0)["steady"]  # too few
    assert results.steadiness([1e-6, -1e-6, 2e-6], 1.0)["steady"]  # near zero: against the scale
    assert not results.steadiness([], 1.0)["steady"]


def test_solver_and_mesh_check_logs():
    log = ("Time = 99\n\nsmoothSolver:  Solving for Ux, Initial residual = 0.5, Final residual = 0.01\n"
           "Time = 100\n\nsmoothSolver:  Solving for Ux, Initial residual = 0.00012, Final residual = 1e-06\n"
           "GAMG:  Solving for p, Initial residual = 0.0034, Final residual = 0.0001, No Iterations 3\n")
    assert results.residuals(log) == {"Ux": 0.00012, "p": 0.0034}
    check = results.mesh_check("    cells:            68782\n    Mesh non-orthogonality Max: 34.01 average: 4.2\n"
                               "    Max skewness = 0.3712 OK.\n\nMesh OK.\n")
    assert check == {"cells": 68782, "max_non_orthogonality_deg": 34.0, "max_skewness": 0.37, "failed_checks": 0}
    assert results.mesh_check("Failed 2 mesh checks.\n")["failed_checks"] == 2


def test_cut_through_the_mesh(tmp_path):
    channel = Channel()
    channel.write_mesh(str(tmp_path))
    mesh = results.read_mesh(str(tmp_path))
    u, v, n = results.plane_axes((0, -1, 0), (1, 0, 0))
    assert u == approx((1, 0, 0)) and v == approx((0, 0, 1)) and n == approx((0, -1, 0))
    assert results.plane_axes((2, 0, 0))[0] == approx((0, 1, 0))  # x is the normal: y goes to the right
    with pytest.raises(ValueError):
        results.plane_axes((0, 0, 0))
    cut = results.slice_cells(mesh, (0.0, 0.004, 0.0), (0, -1, 0), (1, 0, 0))
    assert sorted(c for c, _polygon in cut) == [0, 1, 2, 3, 8, 9, 10, 11]  # the row of cells at y < 0.01
    by_cell = dict(cut)
    xs = sorted(p[0] for p in by_cell[1])
    zs = sorted(p[1] for p in by_cell[9])
    assert len(by_cell[1]) == 4 and xs == approx([0.1, 0.1, 0.2, 0.2]) and zs == approx([0.01, 0.01, 0.02, 0.02])
    assert results.slice_cells(mesh, (0.0, 0.5, 0.0), (0, 1, 0)) == []  # beside the mesh
    across = results.slice_cells(mesh, (0.05, 0.0, 0.0), (1, 0, 0))
    assert sorted(c for c, _polygon in across) == [0, 4, 8, 12]


# ----------------------------------------------------------------------
# the run, with a stand-in for OpenFOAM
# ----------------------------------------------------------------------

INSTALL = openfoam.Install("direct", "/opt/openfoam/bin")


def program_of(argv):
    """The OpenFOAM program a command line runs, without the .exe that Windows adds (openfoam.command)."""
    name = os.path.basename(argv[0])
    return name[:-4] if name.lower().endswith(".exe") else name


class FakeFoam:
    """Does what the programs would on a case folder: blockMesh prints its banner, snappyHexMesh
    writes the channel mesh, simpleFoam writes the fields of the iteration the controlDict ends at."""

    def __init__(self, channel, pressure, speed=0.5, version="v2412", site="openfoam.com", seconds=1.0, nut=None,
                 fail=None):
        self.channel, self.pressure, self.speed, self.nut = channel, pressure, speed, nut
        self.version, self.site, self.seconds, self.fail = version, site, seconds, fail
        self.calls, self.empty_patch, self.clock, self.env = [], None, 0.0, None

    def __call__(self, argv, folder, what, timeout, cancelled=None, env=None):
        program = program_of(argv)
        self.calls.append((program, list(argv[1:])))
        self.env = env
        assert argv[-2:] == ["-case", folder]
        log = os.path.join(folder, "log." + what)
        if program == "blockMesh":
            with open(log, "w") as fh:
                fh.write(BANNER % (self.version, self.site, "x", self.version.lstrip("v")))
            if self.site.endswith("org"):
                raise openfoam.FoamError("OpenFOAM's blockMesh failed: keyword scale is undefined")
            return "End\n", 0.1
        if program == "snappyHexMesh":
            assert "-overwrite" in argv
            self.channel.write_mesh(folder, self.empty_patch)
            return "Finished meshing\n", 0.5
        if program == "checkMesh":
            return "    cells:            %d\n    Max skewness = 0.5 OK.\nMesh OK.\n" % self.channel.cells, 0.1
        assert program == "simpleFoam"
        with open(os.path.join(folder, "system", "controlDict")) as fh:
            end = int(fh.read().split("endTime ")[1].split(";")[0])
        if self.fail and end >= self.fail[0]:
            with open(log, "w") as fh:
                fh.write(self.fail[1])
            raise openfoam.FoamError("OpenFOAM's simpleFoam failed: exit code -8")
        value = self.pressure(end)
        self.channel.write_fields(folder, str(end), self.speed, lambda x: value * (1.0 - x / self.channel.size[0]),
                                  self.nut)
        self.clock += self.seconds
        return "Time = %d\n\nSolving for Ux, Initial residual = 1e-05, Final residual = 1e-07\n" % end, self.seconds


def prepared_case(tmp_path, mode=case.THROUGH):
    folder = str(tmp_path / "case")
    if mode == case.THROUGH:
        setup = through_setup()
        surface = {"wall": box((0, 0, 0), (0.4, 0.02, 0.02))[2:], "inlet_1": box((0, 0, 0), (0.4, 0.02, 0.02))[:1],
                   "outlet_1": box((0, 0, 0), (0.4, 0.02, 0.02))[1:2]}
    else:
        setup = around_setup(speed=0.5)
        surface = {"part": box((0, 0, 0), (0.1, 0.1, 0.1))}
    analysis.write_case(folder, setup, surface)
    return folder, setup


def test_case_folder_holds_the_dictionaries_and_the_surface(tmp_path):
    folder, _setup = prepared_case(tmp_path)
    for name in ("system/controlDict", "system/snappyHexMeshDict", "0/U", "constant/triSurface/part.stl",
                 "constant/triSurface/part.eMesh", analysis.MARKER):
        assert os.path.isfile(os.path.join(folder, *name.split("/"))), name
    stl = open(os.path.join(folder, "constant", "triSurface", "part.stl")).read()
    assert "solid inlet_1" in stl and "solid wall" in stl
    assert "snappyHexMesh -overwrite" in open(os.path.join(folder, analysis.MARKER)).read()


def test_meshing_checks_the_release_and_the_patches(tmp_path):
    folder, setup = prepared_case(tmp_path)
    foam = FakeFoam(Channel(), lambda end: 1.0)
    check, version = analysis.build_mesh(INSTALL, folder, setup, 60.0, runner=foam)
    assert version == "v2412" and check["cells"] == 16
    assert [c[0] for c in foam.calls] == ["blockMesh", "snappyHexMesh", "checkMesh"]
    assert "WM_PROJECT_DIR" not in foam.env or foam.env["WM_PROJECT_DIR"] == os.environ.get("WM_PROJECT_DIR")
    # programs with their settings beside them are told where those are
    beside, _ = prepared_case(tmp_path / "beside")
    analysis.build_mesh(openfoam.Install("direct", "/env/bin", script="/env"), beside, setup, 60.0, runner=foam)
    assert foam.env["WM_PROJECT_DIR"] == "/env" and foam.calls[-1] == ("checkMesh", ["-case", beside])
    # the mesh ran out of the fluid volume: faces are left on the background box
    leaking = FakeFoam(Channel(), lambda end: 1.0)
    leaking.empty_patch = None
    leaking.channel.names = ("inlet_1", "outside", "wall")
    with pytest.raises(analysis.AnalysisError) as err:
        analysis.build_mesh(INSTALL, folder, setup, 60.0, runner=leaking)
    assert "not closed" in str(err.value)
    with pytest.raises(analysis.AnalysisError) as err:
        analysis.build_mesh(INSTALL, folder, setup, 60.0, runner=FakeFoam(Channel(names=("inlet_1", "x", "wall")),
                                                                         lambda end: 1.0))
    assert "outlet_1 (Face2) got no cells" in str(err.value)
    with pytest.raises(analysis.AnalysisError) as err:
        analysis.check_patches(around_setup(), {})
    assert "no surface of the part" in str(err.value)
    # the OpenFOAM Foundation's releases fail on the dictionaries; the message names the real reason
    with pytest.raises(openfoam.FoamError) as err:
        analysis.build_mesh(INSTALL, folder, setup, 60.0, runner=FakeFoam(Channel(), lambda end: 1.0, "11",
                                                                         "openfoam.org"))
    assert "OpenFOAM Foundation" in str(err.value)
    fresh, setup = prepared_case(tmp_path / "slow")
    with pytest.raises(openfoam.FoamError) as err:
        analysis.build_mesh(INSTALL, fresh, setup, 0.5, runner=foam)
    assert "meshing took longer" in str(err.value)


# ----------------------------------------------------------------------
# the check of an installation's solver
# ----------------------------------------------------------------------

def duct_solution(drag=1.0, zigzag=0.0):
    """Developed flow along the check's duct as a correct solver finds it: every cell in balance with
    its neighbours. ``drag`` scales the viscous forces the solver worked with and ``zigzag`` shifts
    alternate cells along one wall, as a build that computes wrongly does."""
    nx, ny, nz = selfcheck.CELLS
    h = selfcheck.SIDE / ny
    gradient = -1e-5  # of p / density
    section = [[0.0] * nz for _ in range(ny)]
    for _ in range(600):  # Gauss-Seidel on drag x nu x (sum of neighbours - 4 u) / h^2 = gradient
        for j in range(ny):
            for k in range(nz):
                total, walls = 0.0, 0
                for jj, kk in ((j + 1, k), (j - 1, k), (j, k + 1), (j, k - 1)):
                    if 0 <= jj < ny and 0 <= kk < nz:
                        total += section[jj][kk]
                    else:
                        walls += 1
                section[j][k] = (total - gradient * h * h / (drag * selfcheck.NU)) / (4 + walls)
    for j in range(0, ny, 2):
        section[j][0] *= 1.0 + zigzag
    dx = selfcheck.LENGTH / nx
    u = [[row[:] for row in section] for _ in range(nx)]
    p = [[[gradient * ((i + 0.5) * dx - selfcheck.LENGTH)] * nz for _ in range(ny)] for i in range(nx)]
    return u, p


def test_solver_check_tells_a_right_solution_from_a_wrong_one():
    assert selfcheck.judge(*duct_solution()) is None
    assert selfcheck.judge(*duct_solution(drag=1.03)) is None  # within what a coarse run may leave
    # a fifth too much viscous drag, as conda-forge's openfoam 2412 computes when it does not keep the gradient
    assert selfcheck.judge(*duct_solution(drag=1.22)) == (
        "the viscous forces it computes are off by up to 18 % of the pressure gradient")
    wrong = selfcheck.judge(*duct_solution(zigzag=0.2))
    assert "off by up to" in wrong and "lopsided (by" in wrong and "symmetric duct" in wrong
    u, p = duct_solution()
    still = [[[0.0] * 8 for _ in range(8)] for _ in range(24)]
    assert selfcheck.judge(still, p) == "it found no flow along a duct with a given inflow"
    assert selfcheck.judge(u, still) == "it found no flow along a duct with a given inflow"


class DuctFoam:
    """Stands in for blockMesh and simpleFoam on the check's case."""

    def __init__(self, version="v2412", site="openfoam.com", **solution):
        self.version, self.site, self.solution, self.calls = version, site, solution, []

    def __call__(self, argv, folder, what, timeout, cancelled=None, env=None):
        self.calls.append((program_of(argv), env))
        assert argv[-2:] == ["-case", folder] and timeout == selfcheck.TIMEOUT
        if what == "blockMesh":
            assert "hex (0 1 2 3 4 5 6 7) (24 8 8)" in open(os.path.join(folder, "system", "blockMeshDict")).read()
            with open(os.path.join(folder, "log.blockMesh"), "w") as fh:
                fh.write(BANNER % (self.version, self.site, "x", self.version.lstrip("v")))
            return "End", 0.1
        channel = Channel(selfcheck.CELLS, (selfcheck.LENGTH, selfcheck.SIDE, selfcheck.SIDE),
                          ("inlet", "outlet", "wall"))
        channel.write_mesh(folder)
        u, p = duct_solution(**self.solution)
        nx, ny, nz = selfcheck.CELLS
        cells = [(i, j, k) for k in range(nz) for j in range(ny) for i in range(nx)]  # as the mesh numbers them
        os.makedirs(os.path.join(folder, "112"))
        for name, cls, values in (("U", "volVectorField", ["(%r 0 0)" % u[i][j][k] for i, j, k in cells]),
                                  ("p", "volScalarField", ["%r" % p[i][j][k] for i, j, k in cells])):
            with open(os.path.join(folder, "112", name), "w") as fh:
                fh.write(HEADER % (cls, name) + "internalField nonuniform List<%s> %d\n(\n%s\n)\n;\n"
                         "boundaryField\n{\n    wall\n    {\n        type zeroGradient;\n    }\n}\n"
                         % ("vector" if name == "U" else "scalar", len(values), "\n".join(values)))
        return "End", 0.5


def test_solver_check_runs_once_per_installation(tmp_path):
    files = selfcheck.case_files()
    assert "simulationType laminar;" in files["constant/turbulenceProperties"]
    assert "type noSlip;" in files["0/U"] and "uniform (0.001 0 0)" in files["0/U"]
    assert "endTime 400;" in files["system/controlDict"] and "nu 1e-06;" in files["constant/transportProperties"]
    # the settings the analyses run with, or passing the check would say nothing about them
    assert files["system/fvSchemes"] == case.fv_schemes(False) and files["system/fvSolution"] == case.fv_solution()

    good = openfoam.Install("direct", "/good/bin", script="/good")
    foam = DuctFoam()
    selfcheck.verify(good, str(tmp_path / "good"), runner=foam)
    assert [c[0] for c in foam.calls] == ["blockMesh", "simpleFoam"]
    assert foam.calls[1][1]["WM_PROJECT_DIR"] == "/good"  # with the installation's environment
    u, p = selfcheck.read_duct(str(tmp_path / "good"))
    expected, _ = duct_solution()
    assert u[18][3][5] == approx(expected[18][3][5]) and u[18][0][0] < u[18][4][4] and p[2][0][0] > p[20][0][0]
    selfcheck.verify(good, str(tmp_path / "again"), runner=foam)  # answered from the first time
    assert len(foam.calls) == 2 and not (tmp_path / "again").exists()

    bad = openfoam.Install("direct", "/conda/bin", script="/conda")
    wrong = DuctFoam(version="2412", drag=1.22, zigzag=0.2)
    for attempt in ("first", "second"):
        with pytest.raises(openfoam.FoamError) as err:
            selfcheck.verify(bad, str(tmp_path / attempt), runner=wrong)
        text = str(err.value)
        assert "this OpenFOAM build (2412, programs in /conda/bin) fails a check of its flow solver" in text
        assert "lopsided" in text and "cannot be trusted" in text and openfoam.ENV_VAR in text
        assert "Install another build" in text and "conda-forge" not in text  # no package is named as faulty
    assert len(wrong.calls) == 2  # not solved again to say it again

    # the other OpenFOAM is told apart before its solver is tried
    other = DuctFoam(version="11", site="openfoam.org")
    with pytest.raises(openfoam.FoamError) as err:
        selfcheck.verify(openfoam.Install("direct", "/foundation/bin"), str(tmp_path / "other"), runner=other)
    assert "OpenFOAM Foundation" in str(err.value) and [c[0] for c in other.calls] == ["blockMesh"]
    for install in (good, bad):
        selfcheck._checked.pop(install, None)


def solved(tmp_path, pressure, mode=case.THROUGH, deadline=1e9, **foam_args):
    folder, setup = prepared_case(tmp_path, mode)
    names = ("inlet_1", "outlet_1", "wall") if mode == case.THROUGH else ("low", "high", "part")
    foam = FakeFoam(Channel(names=names), pressure, **foam_args)
    foam.channel.write_mesh(folder)
    watch = analysis.monitors(setup, 0.01)
    outcome = analysis.solve(openfoam.Install("direct", "/opt/openfoam/bin", script="/opt/openfoam"), folder, setup,
                             case.FINENESS["coarse"], deadline, watch, runner=foam, clock=lambda: foam.clock)
    assert foam.env["WM_PROJECT_DIR"] == "/opt/openfoam"  # the solver gets the installation's environment
    return outcome, setup, foam, folder


def test_solver_stops_when_the_inlet_pressure_has_settled(tmp_path):
    outcome, setup, foam, folder = solved(tmp_path, lambda end: 2.0 + 8.0 * math.exp(-end / 25.0))
    # the last three looks (at 150, 200 and 250 iterations) agree within 1 %
    assert outcome.settled and outcome.stopped == "" and outcome.iterations == 250  # of at most 400
    assert len(outcome.samples) == 5 and outcome.averaged == 3 and outcome.spread < 0.01
    assert outcome.mean["p:inlet_1"] == approx(WATER.density * 2.0 * 0.875, rel=0.01)
    assert outcome.mean["q:outlet_1"] == approx(2e-4) and outcome.max_speed == 0.5
    assert outcome.residuals == {"Ux": 1e-05} and outcome.seconds == approx(5.0)
    # only the newest fields are kept, and the start
    assert [name for _t, name in results.time_folders(folder)] == ["0", "250"]
    assert "endTime 250;" in open(os.path.join(folder, "system", "controlDict")).read()
    numbers = analysis.through_numbers(setup, outcome, geometry.IDENTITY)
    assert numbers["pressure_drop_pa"] == approx(outcome.mean["p:inlet_1"], rel=1e-3)
    assert numbers["inlets"][0]["flow_l_min"] == approx(12.0) and numbers["inlets"][0]["faces"] == ["Face3"]
    assert numbers["outlets"][0]["share_of_flow"] == 1.0 and numbers["flow_imbalance_percent"] == 0.0
    assert numbers["total_pressure_loss_pa"] == approx(numbers["pressure_drop_pa"])  # equal areas, equal speeds
    assert numbers["loss_coefficient"] == approx(numbers["pressure_drop_pa"] / (0.5 * WATER.density * 0.25), rel=5e-3)
    assert numbers["power_lost_w"] == approx(numbers["pressure_drop_pa"] * 2e-4, rel=1e-3)
    assert numbers["force_on_walls_n"][0] > 0


def test_flow_that_keeps_changing_is_averaged_and_said_to(tmp_path):
    outcome, setup, _foam, _folder = solved(tmp_path, lambda end: 2.0 + 0.2 * (-1) ** (end // 50))
    assert not outcome.settled and outcome.stopped == "iterations" and outcome.iterations == 400
    assert outcome.averaged == 4 and outcome.spread == approx(0.2, rel=0.01)
    assert outcome.mean["p:inlet_1"] == approx(WATER.density * 2.0 * 0.875, rel=1e-6)  # the swings average out


def test_solver_stops_at_the_time_allowed(tmp_path):
    outcome, _setup, foam, _folder = solved(tmp_path, lambda end: 2.0 + 0.2 * (-1) ** (end // 50), deadline=250.0,
                                           seconds=100.0)
    assert outcome.stopped == "time" and outcome.iterations == 100 and not outcome.settled
    assert [c[0] for c in foam.calls].count("simpleFoam") == 2  # a third batch would not have fitted


def test_diverged_solutions_are_named(tmp_path):
    with pytest.raises(analysis.AnalysisError) as err:
        solved(tmp_path / "a", lambda end: 2.0 if end < 150 else 1e30)
    assert "diverged" in str(err.value) and "iteration 150" in str(err.value)
    with pytest.raises(analysis.AnalysisError) as err:
        solved(tmp_path / "b", lambda end: float("nan"))
    assert "diverged" in str(err.value)
    crash = "#0 Foam::error::printStack\n#1 Foam::sigFpe::sigHandler(int)\nFloating point exception\n"
    with pytest.raises(analysis.AnalysisError) as err:
        solved(tmp_path / "c", lambda end: 2.0, fail=(100, crash))
    assert "diverged" in str(err.value) and "between iterations 50 and 100" in str(err.value)
    with pytest.raises(openfoam.FoamError) as err:  # any other failure is passed on as it is
        solved(tmp_path / "d", lambda end: 2.0, fail=(50, "cannot find file\n"))
    assert "exit code" in str(err.value)


def test_forces_on_a_part_in_a_stream(tmp_path):
    outcome, setup, _foam, _folder = solved(tmp_path, lambda end: 3.0, mode=case.AROUND, nut=0.0)
    assert outcome.settled and outcome.iterations == analysis.MIN_ITERATIONS
    assert setup.walls == ["part"] and outcome.mean["fx"] > 0
    drag = outcome.mean["fx"]
    frame = geometry.flow_frame((0, -1, 0))  # the stream runs along -Y in the document
    numbers = analysis.around_numbers(setup, outcome, frame, 0.01)
    q = 0.5 * AIR.density * 0.25
    assert numbers["drag_n"] == approx(drag, rel=1e-3) and numbers["force_n"][1] == approx(-drag, rel=1e-3)
    assert numbers["drag_coefficient"] == approx(drag / (q * 0.01), rel=5e-3)
    assert numbers["drag_power_w"] == approx(drag * 0.5, rel=1e-3) and numbers["dynamic_pressure_pa"] == approx(q, rel=1e-3)
    assert numbers["pressure_share_of_drag"] == 0.0  # this channel's walls feel friction only
    wing = analysis.around_numbers(setup, outcome, frame, 0.01, reference_area=0.02)
    assert wing["drag_coefficient"] == approx(numbers["drag_coefficient"] / 2, rel=5e-3)
    assert analysis.monitors(setup, 0.01) == [analysis.Monitor("fx", q * 0.01)]


def test_what_is_watched_in_a_passage():
    openings = pipe_openings() + [case.Opening("outlet_2", "outlet", 1e-4, (0.2, 0, 0.05), (0, 0, 1), None, 0.0)]
    watch = analysis.monitors(through_setup(openings=openings))
    assert [m.key for m in watch] == ["p:inlet_1", "q:outlet_1", "q:outlet_2"]
    assert watch[1].scale == approx(1e-4)
    assert [m.key for m in analysis.monitors(through_setup())] == ["p:inlet_1"]


def test_rounding_and_colour_ranges():
    assert analysis.sig(123456.0) == 123500.0 and analysis.sig(0.00123456, 3) == 0.00123 and analysis.sig(0.0) == 0.0
    assert analysis.sig(-98.76, 2) == -99.0
    assert analysis.value_range([]) == (0.0, 1.0)
    assert analysis.value_range([3.0, 1.0, 2.0]) == (1.0, 3.0)
    values = [float(k) for k in range(1000)] + [1e6]
    assert analysis.value_range(values, 0.01) == (10.0, 990.0)  # the spike at one cell is left out
    low, high = analysis.value_range([5.0, 5.0])
    assert low == 5.0 and high > low


# ----------------------------------------------------------------------
# plots
# ----------------------------------------------------------------------

def test_cut_values_and_the_slice_picture(tmp_path):
    channel = Channel()
    channel.write_mesh(str(tmp_path))
    channel.write_fields(str(tmp_path), "50", speed=0.5, pressure=lambda x: 2.0 - 5.0 * x)
    mesh = results.read_mesh(str(tmp_path))
    fields = results.read_time(str(tmp_path), "50", analysis.FIELDS)
    cells, arrows = analysis.cut_values(mesh, fields, (0, 0.004, 0), (0, -1, 0), (1, 0, 0), "speed", 1000.0)
    assert len(cells) == 8 and all(value == approx(0.5) for _polygon, value in cells)
    assert all(arrow == approx((0.5, 0.0)) for arrow in arrows)  # along the picture's right
    pressures, _arrows = analysis.cut_values(mesh, fields, (0, 0.004, 0), (0, -1, 0), (1, 0, 0), "pressure", 1000.0)
    assert sorted({round(value) for _polygon, value in pressures}) == [250, 750, 1250, 1750]
    png = flow_plot.render_slice(pressures, (0.0, 0.0, 0.4, 0.02), 480, 240, "PRESSURE", "Pa", 250.0, 1750.0,
                                 ["WATER 12 L/MIN"], arrows, 0.5)
    width, height, rgb = decode_png(png)
    assert (width, height) == (480, 240)
    colours = {bytes(rgb[i:i + 3]) for i in range(0, len(rgb), 3)}
    bands = {bytes(flow_plot._rgb255(c)) for c in flow_plot.BANDS}
    assert len(colours & bands) >= 4  # the four pressures, each in its band (the legend shows them all)
    assert bytes(flow_plot.ARROW_RGB) in colours
    # without arrows, and with a window beside the cut: still a picture
    assert decode_png(flow_plot.render_slice(cells, (5.0, 5.0, 6.0, 6.0), 200, 120, "SPEED", "M/S", 0.0, 0.5))[0] == 200


def test_wall_pressure_scene_and_the_3d_view_payload():
    polygons = [[(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)], [(0, 0, 5), (10, 0, 5), (5, 10, 5)]]
    scene = flow_plot.surface_scene(polygons, [-20.0, 80.0], -20.0, 80.0, [((0, 0, 0), (10, 0, 0))])
    obj = scene.objects[0]
    assert len(obj.positions) == 3 * 7 and len(obj.indices) == 3 * 3  # a quad is two triangles
    assert list(obj.tri_color) == [0, 0, len(flow_plot.BANDS) - 1] and len(obj.edge_positions) == 6
    payload = flow_plot.view_payload(polygons, [-20.0, 80.0], -20.0, 80.0)
    assert payload["triangles"] == 3 and payload["lo"] == -20.0 and len(payload["bands"]) == len(flow_plot.BANDS)
    assert set(payload) >= {"positions", "indices", "values"}
    assert flow_plot.view_payload([polygons[0]] * (flow_plot.MAX_VIEW_POLYGONS + 1), [0.0] * (
        flow_plot.MAX_VIEW_POLYGONS + 1), 0.0, 1.0) is None


# ----------------------------------------------------------------------
# the tool
# ----------------------------------------------------------------------

def test_tools_are_registered_and_grouped():
    reg = build_registry()
    tool = reg.get("analyze_flow")
    assert tool.mutates and tool.category == "inspect" and not reg.get("flow_results").mutates
    properties = tool.parameters["properties"]
    assert properties["flow"]["enum"] == ["around", "through"] and properties["mesh"]["enum"] == list(case.FINENESS)
    assert tool.parameters["required"] == ["object"]
    assert group_of("analyze_flow") == "flow" and GROUPS["flow"][1] == ("analyze_flow", "flow_results")
    assert "flow" in ON_REQUEST


def test_openings_are_checked_before_anything_runs():
    good = cfd_tools.parse_openings({"inlets": [{"faces": ["Face3"], "flow_rate": 12}],
                                     "outlets": [{"faces": ["Face2", "Face4"], "pressure": 500}]}, 6)
    assert good[0] == {"kind": "inlet", "name": "inlet_1", "faces": [3], "velocity": None,
                       "flow_rate": approx(2e-4), "pressure": 0.0}
    assert good[1]["faces"] == [2, 4] and good[1]["pressure"] == 500.0 and good[1]["name"] == "outlet_1"

    def error(**args):
        with pytest.raises(ToolError) as err:
            cfd_tools.parse_openings(args, 6)
        return str(err.value)

    assert "needs 'inlets'" in error(inlets=[{"faces": ["Face1"], "velocity": 1}])
    assert "either 'velocity'" in error(inlets=[{"faces": ["Face1"]}], outlets=[{"faces": ["Face2"]}])
    assert "either 'velocity'" in error(inlets=[{"faces": ["Face1"], "velocity": 1, "flow_rate": 2}],
                                        outlets=[{"faces": ["Face2"]}])
    assert "must be positive" in error(inlets=[{"faces": ["Face1"], "velocity": -1}], outlets=[{"faces": ["Face2"]}])
    assert "not a pressure" in error(inlets=[{"faces": ["Face1"], "pressure": 100}], outlets=[{"faces": ["Face2"]}])
    assert "not a velocity" in error(inlets=[{"faces": ["Face1"], "velocity": 1}],
                                     outlets=[{"faces": ["Face2"], "velocity": 1}])
    assert "Face1 is in both" in error(inlets=[{"faces": ["Face1"], "velocity": 1}], outlets=[{"faces": ["Face1"]}])
    assert "Face9 does not exist" in error(inlets=[{"faces": ["Face9"], "velocity": 1}], outlets=[{"faces": ["Face2"]}])


def test_default_cut_shows_the_way_from_inlet_to_outlet():
    straight = pipe_openings()
    assert cfd_tools.default_plane(straight) == ((0, 0, 0), (0.0, -1.0, 0.0))  # a pipe along x: the side view
    elbow = [straight[0], case.Opening("outlet_1", "outlet", 3e-4, (0.2, 0.3, 0.0), (0, 1, 0), None, 0.0)]
    origin, normal = cfd_tools.default_plane(elbow)
    assert origin == (0, 0, 0) and abs(normal[2]) == approx(1.0)  # the plane of the bend
    upright = [case.Opening("inlet_1", "inlet", 3e-4, (0, 0, 0), (0, -1, 0), 1e-4),
               case.Opening("outlet_1", "outlet", 3e-4, (0, 0.4, 0), (0, 1, 0), None, 0.0)]
    assert cfd_tools.default_plane(upright)[1] == (1.0, 0.0, 0.0)
    # whichever way the normal is given, the picture has +Z (else +Y) up
    assert cfd_tools._upright((0, 1, 0), (1, 0, 0)) == approx((0, -1, 0))
    assert cfd_tools._upright((0, -1, 0), (1, 0, 0)) == approx((0, -1, 0))
    assert results.plane_axes(cfd_tools._upright((0, 0, -1), None), None)[1] == approx((0, 1, 0))


def test_kept_case_never_replaces_a_folder(tmp_path):
    class Context:
        file_root = str(tmp_path)

    assert cfd_tools.keep_path(Context(), "") is None
    assert cfd_tools.keep_path(Context(), "flow-case") == os.path.join(os.path.realpath(str(tmp_path)), "flow-case")
    (tmp_path / "taken").mkdir()
    with pytest.raises(ToolError) as err:
        cfd_tools.keep_path(Context(), "taken")
    assert "exists already" in str(err.value)
    with pytest.raises(ToolError):
        cfd_tools.keep_path(Context(), "missing/sub/case")
    with pytest.raises(ToolError):
        cfd_tools.keep_path(Context(), "../outside")
