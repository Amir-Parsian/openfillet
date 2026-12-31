"""Topology optimisation (optimize_topology) on real FreeCAD parts with the real Gmsh and CalculiX.

What the results are checked against:

* the design space's own stiffness against beam and bar formulas (stated at each test);
* the optimized shape against the best plain design of the same mass (a beam of half the width, a bar
  of constant section), which it must beat or match;
* its mass, its connection of supports and loads, its symmetry, and the mesh object and STL it leaves.

Coarse meshes keep the file to about two minutes. Without Gmsh and CalculiX only the refusals that
need no solver run."""

import json
import os
import struct

import pytest
from pytest import approx

from openfillet.tools import fem_tools
from openfillet.tools import topology as topo
from openfillet.tools.topology_tools import SUFFIX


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

E_STEEL = 210000.0  # MPa, S235 in OpenFillet's table
G_STEEL = E_STEEL / (2 * 1.3)


def box(doc, name, dx, dy, dz):
    """A box from (0, 0, 0): Face1 x = 0, Face2 x = dx, Face3 y = 0, Face4 y = dy, Face5 z = 0, Face6 z = dz."""
    import Part

    obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makeBox(dx, dy, dz)
    doc.recompute()
    return obj


def optimize(run, **args):
    args.setdefault("material", "S235")
    args.setdefault("mesh", "coarse")
    res = run.raw("optimize_topology", **args)
    assert not res.is_error, res.text
    return json.loads(res.text), [b for b in res.content if getattr(b, "media_type", "").startswith("image/")]


def refusal(run, **args):
    args.setdefault("material", "S235")
    args.setdefault("mesh", "coarse")
    res = run.raw("optimize_topology", **args)
    assert res.is_error, res.text
    return res.text


def solid_centroid(mesh):
    """(volume, centroid) of the solid a FreeCAD mesh encloses (divergence theorem)."""
    points, facets = mesh.Topology
    volume, moment = 0.0, [0.0, 0.0, 0.0]
    for i, j, k in facets:
        a, b, c = points[i], points[j], points[k]
        v = (a.x * (b.y * c.z - b.z * c.y) - a.y * (b.x * c.z - b.z * c.x) + a.z * (b.x * c.y - b.y * c.x)) / 6.0
        volume += v
        for d, total in enumerate(((a.x + b.x + c.x), (a.y + b.y + c.y), (a.z + b.z + c.z))):
            moment[d] += v * total / 4.0
    return volume, [m / volume for m in moment]


def gyration_about_x(mesh, y0, z0):
    """The mean of (y - y0)^2 + (z - z0)^2 over the solid a FreeCAD mesh encloses: the square of its
    radius of gyration about the axis along x through (y0, z0). The integral of y^2 over a tetrahedron
    with one corner at the origin is V / 10 times (ya^2 + yb^2 + yc^2 + ya yb + ya yc + yb yc)."""
    points, facets = mesh.Topology
    volume = total = 0.0
    for i, j, k in facets:
        a, b, c = points[i], points[j], points[k]
        ya, yb, yc, za, zb, zc = a.y - y0, b.y - y0, c.y - y0, a.z - z0, b.z - z0, c.z - z0
        v = (a.x * (yb * zc - zb * yc) - ya * (b.x * zc - zb * c.x) + za * (b.x * yc - yb * c.x)) / 6.0
        volume += v
        total += v / 10.0 * (ya * ya + yb * yb + yc * yc + ya * yb + ya * yc + yb * yc
                             + za * za + zb * zb + zc * zc + za * zb + za * zc + zb * zc)
    return total / volume


def read_stl(path):
    """(points, triangles as point indices) of a binary STL, with equal corners merged."""
    with open(path, "rb") as fh:
        data = fh.read()
    count = struct.unpack_from("<I", data, 80)[0]
    assert len(data) == 84 + 50 * count
    index, points, tris = {}, [], []
    for i in range(count):
        values = struct.unpack_from("<12f", data, 84 + 50 * i)
        tri = []
        for k in (3, 6, 9):
            p = values[k:k + 3]
            if p not in index:
                index[p] = len(points)
                points.append(p)
            tri.append(index[p])
        tris.append(tuple(tri))
    return points, tris


# ----------------------------------------------------------------------
# a cantilever: stiffer than the plain design of the same mass; the mesh object, undo and STL
# ----------------------------------------------------------------------

@needs_solver
def test_cantilever_beats_a_plain_beam_of_the_same_mass(run, doc, ctx, tmp_path):
    block = box(doc, "Block", 100, 50, 20)
    run("set_material", objects=["Block"], material="S235")
    ctx.state["browser_view"] = True  # as in the web app: the result is kept for its 3D view
    undo_before = list(doc.UndoNames)
    path = str(tmp_path / "optimized.stl")
    r, images = optimize(run, object="Block", fixed_faces=["Face1"], keep_percent=50, export=path, material=None,
                         loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}])

    # the design space itself, against a cantilever with an end load: F L^3 / (3 E I) + 6 F L / (5 G A)
    inertia = 50 * 20 ** 3 / 12.0
    delta = 1000 * 100 ** 3 / (3 * E_STEEL * inertia) + 6 * 1000 * 100 / (5 * G_STEEL * 50 * 20)  # 0.0491 mm
    s = r["stiffness"]
    assert s["design_space_displacement_at_loads_mm"] == approx(delta, rel=0.05)
    assert s["design_space_compliance_n_mm"] == approx(1000 * delta, rel=0.05)

    # half the mass is kept, in one piece from the support to the load
    assert r["kept_percent"] == approx(50, abs=2) and r["one_piece"] is True and "pieces" not in r
    assert r["mass_kg"]["design_space"] == approx(7850e-9 * 100000, rel=1e-3)
    assert r["mass_kg"]["optimized"] == approx(0.5 * 0.785, rel=0.04)
    assert r["mass_kg"]["saved"] == approx(r["mass_kg"]["design_space"] - r["mass_kg"]["optimized"], abs=1e-3)
    assert r["material"]["source"] == "assigned" and r["kept_solid"]["faces"] == ["Face1", "Face2"]

    # the loop: the compliance of its model falls and settles
    history = r["history"]["compliance_n_mm"]
    assert r["iterations"] >= 10 and r["converged"] is True and r["stopped"] == "converged"
    assert history[-1] < 0.4 * history[0] and history[-1] <= 1.01 * min(history)
    assert all(b <= a * 1.02 for a, b in zip(history, history[1:]))

    # the plain design of the same mass is the beam at half its width: beam theory gives it twice the
    # deflection (I goes with the width). The optimized shape moves the material to the top and bottom
    # and deflects clearly less (1.67 times the full block on this coarse mesh, 1.45 times on the default one).
    assert 1.0 < s["compliance_ratio"] < 0.9 * 2.0
    assert s["optimized_displacement_at_loads_mm"] == approx(s["compliance_ratio"] * delta, rel=0.06)
    assert s["stiffness_percent_of_design_space"] == approx(100.0 / s["compliance_ratio"], rel=0.01)

    # the check of the kept material: more stressed than the full block, still far from yield here
    check = r["check"]
    assert check["yield_strength_mpa"] == 235 and 1 < check["safety_factor"] < check["design_space"]["safety_factor"]
    assert check["max_von_mises_mpa"] > check["design_space"]["max_von_mises_mpa"]
    assert check["von_mises_99_percent_below_mpa"] <= check["max_von_mises_mpa"]
    assert "stepped surface" in check["note"] and "analyze_stress" in r["next"]
    assert "kept %s %% of the design space" % r["kept_percent"] in r["summary"]
    assert "one piece" in r["summary"] and "Block optimized" in r["summary"]

    # the document: one new mesh object, a closed solid of the kept volume; the design space is hidden
    feat = doc.getObject("Block" + SUFFIX)
    assert feat is not None and feat.TypeId == "Mesh::Feature" and feat.Label == "Block optimized"
    assert r["optimized"]["object"] == feat.Name and r["optimized"]["watertight"] is True
    assert feat.Mesh.isSolid() and not feat.Mesh.hasNonManifolds() and feat.Mesh.CountFacets == r["optimized"]["triangles"]
    volume, centroid = solid_centroid(feat.Mesh)
    assert volume == approx(r["volume_mm3"]["optimized"], rel=0.03) == approx(r["optimized"]["volume_mm3"], rel=1e-3)
    assert feat.Visibility and not block.Visibility
    bb = feat.Mesh.BoundBox  # it fills the design space from the support to the load, and no more
    assert (bb.XMin, bb.XMax) == approx((0, 100), abs=1e-3) and bb.YMin > -1e-3 and bb.ZMax < 20 + 1e-3
    # the same load up or down: the shape is (nearly) the same above and below the middle plane
    assert centroid[2] == approx(10, abs=1.0) and centroid[1] == approx(25, abs=1.5)

    # the picture, and the result for the web app's 3D view (shown in place of the new object)
    assert len(images) == 1 and "von Mises" in r["plot"]
    view = fem_tools.view_result(ctx)
    assert view["object"] == feat.Name and view["triangles"] > 0 and view["unit"] == "MPa"

    # the STL: the same closed surface
    assert r["export"]["path"] == path and os.path.getsize(path) == r["export"]["bytes"]
    points, tris = read_stl(path)
    assert len(tris) == r["export"]["triangles"] == r["optimized"]["triangles"]
    assert topo.non_manifold(tris) == ([], [])
    assert topo.enclosed_volume(points, tris) == approx(volume, rel=1e-4)
    assert "already exists" in refusal(run, object="Block", fixed_faces=["Face1"], export=path,
                                       loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}])

    # one undo step takes the mesh object away and shows the design space again
    assert list(doc.UndoNames) == ["Copilot: optimize_topology"] + undo_before
    doc.undo()
    assert doc.getObject("Block" + SUFFIX) is None and block.Visibility
    assert fem_tools.view_result(ctx) is None

    # analyze_stress on the plain beam of the same mass confirms the factor 2 it is compared with
    box(doc, "Plain", 100, 25, 20)
    plain = run("analyze_stress", object="Plain", fixed_faces=["Face1"], material="S235", mesh="coarse", plot="none",
                loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}])
    plain_deflection = plain["displacement"]["max_displacement_mm"]
    assert plain_deflection == approx(2 * delta, rel=0.06)
    assert r["check"]["max_displacement_mm"] < 0.9 * plain_deflection


# ----------------------------------------------------------------------
# a bar in tension keeps a straight load path
# ----------------------------------------------------------------------

@needs_solver
def test_tension_bar_keeps_a_straight_member(run, doc):
    box(doc, "Bar", 100, 20, 20)
    r, images = optimize(run, object="Bar", fixed_faces=["Face1"], plot="density", view="front",
                         loads=[{"faces": ["Face2"], "force": 1000, "direction": [1, 0, 0]}])
    s = r["stiffness"]
    # the full bar stretches F L / (E A)
    stretch = 1000 * 100 / (E_STEEL * 20 * 20)  # 1.19e-3 mm
    assert s["design_space_displacement_at_loads_mm"] == approx(stretch, rel=0.03)
    # The stiffest shape with a share k of the volume is a straight member of constant section between
    # the end plates that stay whole (a share f of the length): it stretches f + (1 - f)^2 / (k - f)
    # times the full bar. The result cannot be stiffer, and should be close.
    k, f = r["kept_percent"] / 100.0, r["kept_solid"]["percent_of_design_space"] / 100.0
    best = f + (1 - f) ** 2 / (k - f)
    assert 0.97 * best < s["compliance_ratio"] < 1.25 * best
    assert r["one_piece"] is True and r["kept_percent"] == approx(50, abs=2)
    assert len(images) == 1 and "density" in r["plot"]
    # the member runs along the bar's axis: every slice of the result is centred on it
    mesh = doc.getObject("Bar" + SUFFIX).Mesh
    assert mesh.isSolid() and not mesh.hasNonManifolds()
    slices = {}
    for p in mesh.Points:
        slices.setdefault(min(9, int(p.x / 10.0)), []).append((p.y, p.z))
    assert sorted(slices) == list(range(10))
    for pts in slices.values():
        assert sum(y for y, _z in pts) / len(pts) == approx(10, abs=2.5)
        assert sum(z for _y, z in pts) / len(pts) == approx(10, abs=2.5)
    _volume, centroid = solid_centroid(mesh)
    assert centroid == approx([50, 10, 10], abs=1.5)


@needs_solver
def test_bar_in_torsion_becomes_a_tube(run, doc):
    box(doc, "Bar", 100, 20, 20)
    r, _ = optimize(run, object="Bar", fixed_faces=["Face1"], plot="none",
                    loads=[{"faces": ["Face2"], "torque": 10, "axis": [1, 0, 0], "point": [100, 10, 10]}])
    # the full square bar twists T L / (G J) with J = 0.1406 a^4, so the torque's work is T^2 L / (G J)
    work = 10000.0 ** 2 * 100 / (G_STEEL * 0.1406 * 20 ** 4)  # 5.50 N mm
    assert r["stiffness"]["design_space_compliance_n_mm"] == approx(work, rel=0.02)
    assert r["loads"]["applied_force_n"] == approx([0, 0, 0], abs=1e-6)
    assert r["kept_percent"] == approx(50, abs=2) and r["one_piece"] is True
    # Half the section as a tube of the full width twists about 1.5 times as much as the solid bar
    # (J of the 20 mm square less J of the hollow); the same area as a solid bar in the middle would
    # twist 4 times as much (J goes with the area squared).
    assert 1.3 < r["stiffness"]["compliance_ratio"] < 2.0
    mesh = doc.getObject("Bar" + SUFFIX).Mesh
    assert mesh.isSolid() and not mesh.hasNonManifolds() and r["optimized"]["watertight"] is True
    # The material sits away from the axis. The square of the radius of gyration about it is a^2 / 6:
    # 66.7 mm2 for the full section, 33 for half the area in the middle, 100 for half the area as a tube.
    assert gyration_about_x(Part_box_mesh(20), 10, 10) == approx(20 ** 2 / 6.0, rel=1e-6)
    assert gyration_about_x(mesh, 10, 10) > 85


def Part_box_mesh(a):
    """The mesh of a 100 x a x a bar, to check gyration_about_x against a^2 / 6."""
    import MeshPart
    import Part

    return MeshPart.meshFromShape(Shape=Part.makeBox(100, a, a), LinearDeflection=0.1)


# ----------------------------------------------------------------------
# symmetry: of the problem, as a boundary condition, and as an option
# ----------------------------------------------------------------------

@needs_solver
def test_symmetric_problem_gives_a_symmetric_shape_and_half_models_agree(run, doc):
    # a beam held at both ends with a load on its top: symmetric about the plane x = 50
    box(doc, "Bridge", 100, 40, 10)
    load = {"faces": ["Face4"], "force": 1000, "direction": [0, -1, 0]}
    full, _ = optimize(run, object="Bridge", fixed_faces=["Face1", "Face2"], loads=[load], plot="none")
    assert full["one_piece"] is True and full["kept_percent"] == approx(50, abs=2)
    volume, centroid = solid_centroid(doc.getObject("Bridge" + SUFFIX).Mesh)
    assert centroid[0] == approx(50, abs=1.5) and centroid[2] == approx(5, abs=0.5)
    assert centroid[1] > 21  # more material under the loaded top face than at the bottom

    # the left half with a symmetry face where it was cut carries half the load and moves the same
    box(doc, "Half", 50, 40, 10)
    half, _ = optimize(run, object="Half", fixed_faces=["Face1"], symmetry_faces=["Face2"], plot="none",
                       loads=[dict(load, force=500)])
    assert "symmetry plane" in half["supports"][1]
    assert half["stiffness"]["design_space_displacement_at_loads_mm"] == approx(
        full["stiffness"]["design_space_displacement_at_loads_mm"], rel=0.03)
    assert half["stiffness"]["design_space_compliance_n_mm"] == approx(
        0.5 * full["stiffness"]["design_space_compliance_n_mm"], rel=0.03)
    assert half["stiffness"]["compliance_ratio"] == approx(full["stiffness"]["compliance_ratio"], rel=0.1)
    assert half["one_piece"] is True
    half_mesh = doc.getObject("Half" + SUFFIX).Mesh
    assert half_mesh.isSolid() and half_mesh.BoundBox.XMax == approx(50, abs=1e-3)  # it reaches the symmetry plane


@needs_solver
def test_symmetry_option_mirrors_the_shape_under_a_lopsided_load(run, doc):
    # pulled and bent at once, the top and the bottom of the plate are loaded differently
    box(doc, "Plate", 100, 50, 10)
    args = dict(object="Plate", fixed_faces=["Face1"], plot="none",
                loads=[{"faces": ["Face2"], "force": 1000, "direction": [2, -1, 0]}])
    free, _ = optimize(run, **args)
    _v, lopsided = solid_centroid(doc.getObject("Plate" + SUFFIX).Mesh)
    mirrored, _ = optimize(run, symmetry=["y"], **args)
    assert mirrored["symmetry"] == ["y"] and mirrored["one_piece"] is True
    # the second result replaces the first on screen
    first, second = doc.getObject("Plate" + SUFFIX), doc.getObject("Plate" + SUFFIX + "001")
    assert second is not None and second.Visibility and not first.Visibility
    _v, centred = solid_centroid(second.Mesh)
    assert abs(lopsided[1] - 25) > 3  # without the option the material gathers on the side that is pulled
    assert abs(centred[1] - 25) < 0.75
    # symmetry costs stiffness here (the lower half carries little): the constraint cannot make it stiffer
    assert 0.98 * free["stiffness"]["compliance_ratio"] < mirrored["stiffness"]["compliance_ratio"] < \
        1.6 * free["stiffness"]["compliance_ratio"]


@needs_solver
def test_keep_faces_stay_solid(run, doc):
    box(doc, "Plate", 100, 50, 10)
    r, _ = optimize(run, object="Plate", fixed_faces=["Face1"], keep_faces=["Face4"], keep_depth_mm=4, plot="none",
                    loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, -1, 0]}])
    kept = r["kept_solid"]
    assert kept["faces"] == ["Face1", "Face2", "Face4"] and kept["depth_mm"] == 4
    # strips 4 mm deep behind the three faces: (2 x 50 + 100 - 2 x 4) x 4 of 100 x 50 = 15.4 %, as whole elements
    assert kept["percent_of_design_space"] == approx(100 * (2 * 50 + 100 - 8) * 4 / 5000.0, rel=0.1)
    assert r["kept_percent"] == approx(50, abs=2) and r["one_piece"] is True
    # the whole face y = 50 is still there: the top of the result has (nearly) the area of the face
    mesh = doc.getObject("Plate" + SUFFIX).Mesh
    top = sum(f.Area for f in mesh.Facets if all(abs(p[1] - 50) < 1e-6 for p in f.Points))
    assert top == approx(100 * 10, rel=0.02)
    # without keep_faces a good part of that face goes
    free, _ = optimize(run, object="Plate", fixed_faces=["Face1"], plot="none",
                       loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, -1, 0]}])
    mesh = doc.getObject("Plate" + SUFFIX + "001").Mesh
    assert sum(f.Area for f in mesh.Facets if all(abs(p[1] - 50) < 1e-6 for p in f.Points)) < 0.8 * top
    assert free["kept_solid"]["faces"] == ["Face1", "Face2"]


# ----------------------------------------------------------------------
# refusals
# ----------------------------------------------------------------------

def test_refusals_that_need_no_solver(run, doc):
    box(doc, "Block", 100, 50, 20)
    load = {"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}
    before = (list(doc.UndoNames), [o.Name for o in doc.Objects])
    assert "no loads: give loads" in refusal(run, object="Block", fixed_faces=["Face1"])
    assert "no supports: give fixed_faces" in refusal(run, object="Block", loads=[load])
    for percent in (5, 95):
        text = refusal(run, object="Block", fixed_faces=["Face1"], loads=[load], keep_percent=percent)
        assert "keep_percent is the share of the design space to keep, from 10 to 90 (got %d)" % percent in text
    assert "max_iterations must be from 10 to 200" in refusal(run, object="Block", fixed_faces=["Face1"],
                                                               loads=[load], max_iterations=2)
    assert "Face2 is also a support" in refusal(run, object="Block", fixed_faces=["Face1", "Face2"], loads=[load])
    assert "Face9 does not exist" in refusal(run, object="Block", fixed_faces=["Face1"], loads=[load],
                                             keep_faces=["Face9"])
    assert ".stl" in refusal(run, object="Block", fixed_faces=["Face1"], loads=[load], export="shape.step")
    # loads that depend on the layout are not offered
    assert "unknown parameter" in refusal(run, object="Block", fixed_faces=["Face1"], loads=[load], gravity=True)
    assert (list(doc.UndoNames), [o.Name for o in doc.Objects]) == before


@needs_solver
def test_refusals_after_meshing_leave_the_document_alone(run, doc):
    import Part

    # Every part is made before the first call: FreeCAD 1.0 records what a test adds to the document after
    # a refused call as an undo step of its own, under that call's name.
    box(doc, "Block", 100, 50, 20)
    box(doc, "Rod", 200, 3, 3)
    box(doc, "Sheet", 200, 100, 3)
    wedge = doc.addObject("Part::Feature", "Wedge")
    wedge.Shape = Part.makeBox(100, 50, 20).cut(Part.makeBox(60, 30, 20))  # an L: a corner is missing
    doc.recompute()
    load = {"faces": ["Face2"], "force": 1000, "direction": [0, 0, -1]}
    before = (list(doc.UndoNames), [o.Name for o in doc.Objects])

    text = refusal(run, object="Block", fixed_faces=["Face1"], loads=[load], time_limit_s=2)
    assert "too large for the time limit" in text and "time_limit_s" in text and "mesh='coarse'" in text

    # the faces that must stay take more than keep_percent leaves
    text = refusal(run, object="Block", fixed_faces=["Face1"], loads=[load], keep_percent=20,
                   keep_faces=["Face6"], keep_depth_mm=8)
    assert "leaves nothing to place" in text and "keep_depth" in text

    # a bar a few elements across has no room to move material
    text = refusal(run, object="Rod", fixed_faces=["Face1"],
                   loads=[{"faces": ["Face2"], "force": 10, "direction": [0, 0, -1]}])
    assert "is a bar" in text and "one element thick" in text and "mesh='fine'" in text

    # a sheet one element thick that the load bends: elements that coarse are far too stiff for it
    sheet_load = {"faces": ["Face2"], "force": 10, "direction": [0, 0, -1]}
    text = refusal(run, object="Sheet", fixed_faces=["Face1"], loads=[sheet_load])
    assert "too coarse to optimise" in text and "element(s) thick" in text and "thicker design space" in text

    # a design space that is not its own mirror image cannot give a mirrored result
    faces = wedge.Shape.Faces
    low = ["Face%d" % (i + 1) for i, f in enumerate(faces) if abs(f.CenterOfMass.x - 100) < 1e-6]
    top = ["Face%d" % (i + 1) for i, f in enumerate(faces) if abs(f.CenterOfMass.y - 50) < 1e-6]
    text = refusal(run, object="Wedge", fixed_faces=low, symmetry=["y"],
                   loads=[{"faces": top, "force": 100, "direction": [0, -1, 0]}])
    assert "not mirror symmetric about the y plane" in text

    assert (list(doc.UndoNames), [o.Name for o in doc.Objects]) == before
    assert all(o.Visibility for o in doc.Objects)


@needs_solver
def test_in_plane_sheet_is_optimized_as_a_pattern(run, doc):
    # the same sheet loaded in its own plane is fine with one element through the thickness
    box(doc, "Sheet", 200, 100, 3)
    r, _ = optimize(run, object="Sheet", fixed_faces=["Face1"], plot="none", keep_percent=40, min_member_mm=12,
                    loads=[{"faces": ["Face2"], "force": 1000, "direction": [0, -1, 0]}])
    assert any("one element thick" in note for note in r["notes"])
    assert r["one_piece"] is True and r["kept_percent"] == approx(40, abs=2) and r["min_member_mm"] == 12
    # a cantilever of depth h: F L^3 / (3 E I) + 6 F L / (5 G A), I = t h^3 / 12
    delta = 1000 * 200 ** 3 / (3 * E_STEEL * 3 * 100 ** 3 / 12.0) + 6 * 1000 * 200 / (5 * G_STEEL * 300)
    assert r["stiffness"]["design_space_displacement_at_loads_mm"] == approx(delta, rel=0.06)
    # A sheet thinned evenly to the same mass gives 1 / 0.4 = 2.5. Under a load in its plane a sheet has
    # little to gain from a pattern (it cannot move material away from a neutral plane), so the result
    # is about as stiff as that, not far stiffer.
    assert 1.5 < r["stiffness"]["compliance_ratio"] < 2.75
    mesh = doc.getObject("Sheet" + SUFFIX).Mesh
    assert mesh.isSolid() and (mesh.BoundBox.ZMin, mesh.BoundBox.ZMax) == approx((0, 3), abs=1e-3)
