"""analyze_assembly_stress with the real Gmsh and CalculiX: numbers against formulas.

Steel: E = 210 000 MPa, nu = 0.3 (S235). Each test states the formula it checks.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import time

import pytest
from pytest import approx

from openfillet.tools import fem, fem_tools
from openfillet.tools import fem_assembly as fa
from openfillet.tools import fem_assembly_tools as tools

E = 210000.0


def _have_solver():
    try:
        import FreeCAD

        fem_tools.find_programs(FreeCAD)
        return True
    except Exception:
        return False


HAVE_SOLVER = _have_solver()
if not HAVE_SOLVER and os.environ.get("OPENFILLET_REQUIRE_FEM"):  # CI installs them: never skip there
    raise RuntimeError("OPENFILLET_REQUIRE_FEM is set but gmsh or ccx was not found")
needs_solver = pytest.mark.skipif(not HAVE_SOLVER, reason="gmsh and ccx are not installed")


def part(doc, run, name, shape, material="S235"):
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    if material:
        run("set_material", objects=[name], material=material)
    return obj


def plane(obj, axis, value):
    """The flat face of ``obj`` whose centre has coordinate ``value`` along ``axis``."""
    found = ["Face%d" % (i + 1) for i, f in enumerate(obj.Shape.Faces)
             if type(f.Surface).__name__ == "Plane" and abs(getattr(f.CenterOfMass, axis) - value) < 1e-6]
    assert len(found) == 1, found
    return found[0]


def on(obj, *faces):
    return {"object": obj.Name, "faces": list(faces)}


def analyze(run, **args):
    args.setdefault("mesh", "coarse")
    args.setdefault("plot", "none")
    res = run.raw("analyze_assembly_stress", **args)
    assert not res.is_error, res.text
    return json.loads(res.text)


def refused(run, **args):
    args.setdefault("mesh", "coarse")
    args.setdefault("plot", "none")
    res = run.raw("analyze_assembly_stress", **args)
    assert res.is_error, res.text[:300]
    return res.text


def by_name(result):
    return {p["object"]: p for p in result["parts"]}


@pytest.fixture
def cubes(App, doc, run):
    """Two 10 mm steel cubes, one on the other."""
    import Part

    lower = part(doc, run, "Lower", Part.makeBox(10, 10, 10))
    upper = part(doc, run, "Upper", Part.makeBox(10, 10, 10, App.Vector(0, 0, 10)))
    return lower, upper


# ----------------------------------------------------------------------
# touching faces
# ----------------------------------------------------------------------

def test_touching_faces_of_flat_and_round_pairs(App):
    import Part

    V = App.Vector
    box = Part.makeBox(10, 10, 10)

    def touch(a, b, tolerance=0.01):
        return [(i, j, round(area, 2)) for i, j, area in tools.touching_faces(a, b, tolerance)]

    assert touch(box, Part.makeBox(10, 10, 10, V(0, 0, 10))) == [(6, 5, 100.0)]
    # a gap inside the tolerance still touches (measured by sampling: the faces do not coincide), a wider one not
    found = tools.touching_faces(box, Part.makeBox(10, 10, 10, V(0, 0, 10.005)), 0.01)
    assert [(i, j) for i, j, _area in found] == [(6, 5)] and found[0][2] == approx(100.0, rel=0.01)
    assert touch(box, Part.makeBox(10, 10, 10, V(0, 0, 10.05))) == []
    assert touch(box, Part.makeBox(10, 10, 10, V(0, 0, 10.05)), tolerance=0.1) != []
    # an edge or a corner in common is no connection
    assert touch(box, Part.makeBox(10, 10, 10, V(10, 0, 10))) == []
    assert touch(box, Part.makeBox(10, 10, 10, V(10, 10, 10))) == []
    # partial overlap: 6 x 4 mm
    assert touch(box, Part.makeBox(10, 10, 10, V(4, 6, 10))) == [(6, 5, 24.0)]
    # a pin in a hub: the hole's wall on the pin, 2 pi r h = 2 pi 5 10
    hub = Part.makeCylinder(15, 10).cut(Part.makeCylinder(5, 10))
    pin = Part.makeCylinder(5, 30, V(0, 0, -10))
    (hole, shank, area), = tools.touching_faces(hub, pin, 0.01)
    assert type(hub.Faces[hole - 1].Surface).__name__ == "Cylinder" and area == approx(2 * math.pi * 5 * 10, rel=1e-3)
    assert touch(hub, Part.makeCylinder(4.9, 30, V(0, 0, -10))) == []  # a loose pin: 0.1 mm clearance
    # a bolt in a plate: under the head (pi (8^2 - 4^2)) and the shank in the hole (2 pi 4 5)
    plate = Part.makeBox(40, 40, 5, V(-20, -20, 0)).cut(Part.makeCylinder(4, 5))
    bolt = Part.makeCylinder(4, 15, V(0, 0, -5)).fuse(Part.makeCylinder(8, 4, V(0, 0, 5))).removeSplitter()
    areas = sorted(area for _i, _j, area in tools.touching_faces(plate, bolt, 0.01))
    assert areas == approx([2 * math.pi * 4 * 5, math.pi * (64 - 16)], rel=1e-3)
    # a ball or a roller on a plane touch at a point or along a line: no area
    assert touch(box, Part.makeSphere(5, V(5, 5, 15))) == []
    assert touch(box, Part.makeCylinder(3, 10, V(0, 5, 13), V(1, 0, 0))) == []
    with pytest.raises(Exception, match="took longer"):
        tools.touching_faces(box, Part.makeBox(10, 10, 10, V(0, 0, 10)), 0.01, deadline=time.monotonic() - 1.0)


# ----------------------------------------------------------------------
# the solver's face numbers
# ----------------------------------------------------------------------

@needs_solver
def test_element_faces_carry_a_pressure_where_calculix_expects_them(App):
    """A pressure p given to CalculiX on the element faces that element_faces() names for the cube's top
    (*DLOAD element, P<face>) must load exactly that face: the fixed base takes p A = 2 x 100 N upwards."""
    import Part

    gmsh, ccx = fem_tools.find_programs(App)
    workdir = tempfile.mkdtemp(prefix="openfillet_test_")
    try:
        box = Part.makeBox(10, 10, 10)
        brep = os.path.join(workdir, "part1.brep")
        box.exportBrep(brep)
        fineness = fem.FINENESS["coarse"]
        mesh, size, _seconds = fem_tools._mesh(gmsh, workdir, brep, 6, 3.0, fineness, time.monotonic() + 60)
        steel = fem.ElasticMaterial("steel", E, 0.3, 7850.0, 235.0)
        asm = fa.combine([("Box", "Box", mesh, steel, size)])
        cube = asm.parts[0]
        base = sorted(cube.mesh.face_nodes([5]))
        lines = fa.ccx_deck(asm, [], [("FIX%d" % dof, dof, 0.0, base) for dof in (1, 2, 3)], {}).splitlines()
        load = ["*DLOAD"] + ["%d,P%d,2." % (element, face)
                             for (element, face), f in zip(fa.element_faces(cube), cube.mesh.tri_face) if f == 6]
        assert len(load) > 10
        at = lines.index("*NODE FILE")
        fem_tools._solve(ccx, workdir, "\n".join(lines[:at] + load + lines[at:]) + "\n", fineness,
                         time.monotonic() + 60, 1)
        frd = fem.read_frd(fem_tools._read(workdir, "job.frd"))
        reaction = fa.constraint_force(base, frd["FORC"], {})
        assert reaction == approx([0.0, 0.0, 200.0], abs=0.01)
        top = max(u[2] for n, u in frd["DISP"].items())
        assert top < 0 or abs(top) < 1e-5  # pushed down, apart from Poisson bulging
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ----------------------------------------------------------------------
# bonded
# ----------------------------------------------------------------------

@needs_solver
def test_two_bonded_pieces_bend_like_the_fused_solid(App, doc, run):
    """A cantilever 100 x 10 x 10 mm cut in two at mid-length and bonded, 100 N across its tip: the same
    as the one-piece beam from analyze_stress, and as beam theory: deflection F L^3 / (3 E I) with
    I = b h^3 / 12 (0.1905 mm), stress at the root 6 F L / (b h^2) = 60 MPa."""
    import Part

    V = App.Vector
    root = part(doc, run, "Root", Part.makeBox(50, 10, 10))
    tip = part(doc, run, "Tip", Part.makeBox(50, 10, 10, V(50, 0, 0)))
    whole = part(doc, run, "Whole", Part.makeBox(100, 10, 10, V(0, 30, 0)))
    load = {"faces": [plane(tip, "x", 100)], "force": 100, "direction": [0, 0, -1]}
    out = analyze(run, objects=["Root", "Tip"], fixed_faces=[on(root, plane(root, "x", 0))],
                  loads=[dict(load, object="Tip")], mesh="medium")
    res = run.raw("analyze_stress", object="Whole", fixed_faces=[plane(whole, "x", 0)],
                  loads=[{"faces": [plane(whole, "x", 100)], "force": 100, "direction": [0, 0, -1]}],
                  mesh="medium", plot="none")
    assert not res.is_error, res.text
    one = json.loads(res.text)
    theory = 100.0 * 100.0 ** 3 / (3 * E * 10.0 * 10.0 ** 3 / 12)
    assert out["displacement"]["object"] == "Tip"
    assert out["displacement"]["max_displacement_mm"] == approx(one["displacement"]["max_displacement_mm"], rel=0.01)
    assert out["displacement"]["max_displacement_mm"] == approx(theory, rel=0.02)
    assert out["stress"]["object"] == "Root" and out["stress"]["at_support"]
    assert out["stress"]["max_von_mises_mpa"] == approx(one["stress"]["max_von_mises_mpa"], rel=0.05)
    assert out["stress"]["away_from_supports"]["max_von_mises_mpa"] == approx(
        one["stress"]["away_from_supports"]["max_von_mises_mpa"], rel=0.03)
    assert out["stress"]["max_von_mises_mpa"] == approx(60.0, rel=0.06)
    assert out["safety"]["object"] == "Root" and out["safety"]["safety_factor"] == approx(235.0 / 60.0, rel=0.06)
    # the joint: found from the geometry, carrying the whole shear force and, at mid-length, F L / 2 as a moment
    (joint,) = out["connections"]
    assert joint["kind"] == "bonded" and joint["between"] == ["Root", "Tip"] and joint["force_on"] == "Tip"
    assert joint["touching_area_mm2"] == approx(100.0) and joint["nodes_tied"] > 50
    assert joint["force_n"] == approx([0.0, 0.0, 100.0], abs=0.01)
    assert joint["shear_force_n"] == approx(100.0, rel=1e-3) and abs(joint["normal_force_n"]) < 0.01
    assert joint["moment_n_m"] == approx([0.0, -100.0 * 0.05, 0.0], abs=0.01)
    assert out["reaction_force_n"] == approx([0.0, 0.0, 100.0], abs=0.01)
    assert out["equilibrium_error_percent"] < 0.01
    assert out["summary"].startswith("2 parts (1 bonded connection): highest von Mises stress")
    assert [p["object"] for p in out["parts"]] == ["Root", "Tip"] and "stabilised" not in out
    assert out["mesh"]["nodes"] == sum(p["nodes"] for p in out["mesh"]["parts"])
    assert len(doc.Objects) == 3  # nothing added to the document


@needs_solver
def test_steel_and_aluminium_in_series_stretch_by_the_sum(App, doc, run):
    """A bar of 50 mm steel bonded to 50 mm aluminium, 10 x 10 mm, pulled with 1000 N:
    elongation F L1 / (A E1) + F L2 / (A E2), stress F / A = 10 MPa in both, 1000 N through the joint."""
    import Part

    steel = part(doc, run, "Steel", Part.makeBox(50, 10, 10))
    alu = part(doc, run, "Alu", Part.makeBox(50, 10, 10, App.Vector(50, 0, 0)), "aluminium 6061")
    pull = [dict(on(alu, plane(alu, "x", 100)), force=1000, direction=[1, 0, 0])]
    out = analyze(run, objects=["Steel", "Alu"], fixed_faces=[on(steel, plane(steel, "x", 0))], loads=pull)
    parts = by_name(out)
    e_alu = parts["Alu"]["material"]["youngs_modulus_gpa"] * 1000.0
    assert parts["Steel"]["material"]["youngs_modulus_gpa"] == 210.0 and 60000 < e_alu < 75000
    theory = 1000.0 * 50 / (100 * E) + 1000.0 * 50 / (100 * e_alu)
    assert parts["Alu"]["displacement"]["vector_mm"][0] == approx(theory, rel=0.01)
    assert parts["Steel"]["displacement"]["vector_mm"][0] == approx(1000.0 * 50 / (100 * E), rel=0.05)
    assert parts["Alu"]["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.1)
    (joint,) = out["connections"]
    assert joint["force_n"] == approx([-1000.0, 0.0, 0.0], abs=0.01) and joint["normal_force_n"] == approx(-1000.0)
    assert out["safety"]["object"] == "Steel" or out["safety"]["object"] == "Alu"

    # two materials that get as much thinner as each other when pulled (the same nu / E: 0.3 / 210 = 0.1 / 70,
    # given for this analysis) on sliding supports: exactly F / A everywhere, and the elongation exactly the sum
    slide = [dict(on(steel, plane(steel, "x", 0)), fix=["x"]), dict(on(steel, plane(steel, "y", 0)), fix=["y"]),
             dict(on(steel, plane(steel, "z", 0)), fix=["z"]), dict(on(alu, plane(alu, "y", 0)), fix=["y"]),
             dict(on(alu, plane(alu, "z", 0)), fix=["z"])]
    out = analyze(run, objects=["Steel", "Alu"], supports=slide, loads=pull,
                  materials=[{"object": "Alu", "youngs_modulus_gpa": 70, "poisson_ratio": 0.1}])
    parts = by_name(out)
    assert parts["Alu"]["material"]["youngs_modulus_gpa"] == 70.0
    for name in ("Steel", "Alu"):
        stress = parts[name]["stress"]
        # at the joint the two meshes do not match node for node, which leaves some percent of ripple there
        assert stress["max_von_mises_mpa"] == approx(10.0, rel=0.08)
        if "away_from_connections" in stress:
            assert stress["away_from_connections"]["max_von_mises_mpa"] == approx(10.0, rel=0.02)
    assert parts["Alu"]["displacement"]["vector_mm"][0] == approx(1000.0 * 50 / (100 * E) + 1000.0 * 50 / (100 * 70000.0),
                                                                    rel=0.002)
    assert parts["Steel"]["safety"]["safety_factor"] == approx(23.5, rel=0.08)
    # no fixed face anywhere: soft springs keep the parts in place, and carry next to nothing
    assert [s["object"] for s in out["stabilised"]] == ["Steel", "Alu"]
    assert all(s["springs_carry_percent"] < 0.01 for s in out["stabilised"])
    assert out["reaction_force_n"] == approx([-1000.0, 0.0, 0.0], abs=0.01)


@needs_solver
def test_a_pin_bonded_in_a_hub_passes_its_torque(App, doc, run):
    """A 10 mm pin through a hub held on its outside, 10 N m on the pin's end: the bonded cylinder passes
    the torque on, and the free length of the pin is a shaft in torsion: tau = T r / J with
    J = pi r^4 / 2, von Mises sqrt(3) tau = 88.2 MPa."""
    import Part

    hub = part(doc, run, "Hub", Part.makeCylinder(15, 10).cut(Part.makeCylinder(5, 10)))
    pin = part(doc, run, "Pin", Part.makeCylinder(5, 30, App.Vector(0, 0, -10)))
    outer = ["Face%d" % (i + 1) for i, f in enumerate(hub.Shape.Faces)
             if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 15) < 1e-6]
    out = analyze(run, objects=["Hub", "Pin"], fixed_faces=[on(hub, *outer)],
                  loads=[dict(on(pin, plane(pin, "z", 20)), torque=10, axis=[0, 0, 1])])
    (joint,) = out["connections"]
    assert joint["kind"] == "bonded" and joint["touching_area_mm2"] == approx(2 * math.pi * 5 * 10, rel=1e-3)
    assert joint["force_size_n"] < 0.01 and "normal_force_n" not in joint  # a curved joint has no one normal
    # what the hub does to the pin: the opposite of the torque applied (which the coarse mesh makes 0.8 % large)
    assert joint["force_on"] == "Pin" and joint["moment_n_m"] == approx([0.0, 0.0, -10.0], abs=0.15)
    pin_stress = by_name(out)["Pin"]["stress"]
    theory = math.sqrt(3) * 10000.0 * 5 / (math.pi * 5 ** 4 / 2)
    assert pin_stress["at_connection"] == "Hub"  # the peak is where the pin enters the hub
    assert pin_stress["away_from_connections"]["max_von_mises_mpa"] == approx(theory, rel=0.06)
    assert any("where it meets Hub" in w for w in out["warnings"])


# ----------------------------------------------------------------------
# contact
# ----------------------------------------------------------------------

@needs_solver
def test_stacked_beams_bonded_and_in_frictionless_contact(App, doc, run):
    """Two beams 100 x 10 x 5 mm on each other, both clamped at one end, 100 N down on the upper one's tip.
    Bonded they are one beam 10 mm high: F L^3 / (3 E b (2h)^3 / 12) = 0.1905 mm, 6 F L / (b (2h)^2) = 60 MPa.
    In frictionless contact they slide on each other and each carries half the moment with its own
    I = b h^3 / 12: four times the deflection (0.762 mm) and twice the stress (120 MPa)."""
    import Part

    bottom = part(doc, run, "Bottom", Part.makeBox(100, 10, 5))
    top = part(doc, run, "Top", Part.makeBox(100, 10, 5, App.Vector(0, 0, 5)))
    args = dict(objects=["Bottom", "Top"],
                fixed_faces=[on(bottom, plane(bottom, "x", 0)), on(top, plane(top, "x", 0))],
                loads=[dict(on(top, plane(top, "x", 100)), force=100, direction=[0, 0, -1])])
    glued = analyze(run, **args)
    one = 100.0 * 100.0 ** 3 / (3 * E * 10.0 * 10.0 ** 3 / 12)
    assert glued["displacement"]["max_displacement_mm"] == approx(one, rel=0.02)
    assert glued["stress"]["max_von_mises_mpa"] == approx(60.0, rel=0.08)
    assert glued["connections"][0]["touching_area_mm2"] == approx(1000.0)
    # the bond carries the shear flow between the halves: about V Q / I per mm = 1.5 F / (2h) over the length
    assert glued["connections"][0]["shear_force_n"] == approx(1.5 * 100.0 / 10.0 * 100.0, rel=0.05)

    loose = analyze(run, contacts=[{"between": ["Top", "Bottom"]}], **args)
    assert loose["displacement"]["max_displacement_mm"] == approx(4 * one, rel=0.03)
    assert loose["displacement"]["max_displacement_mm"] / glued["displacement"]["max_displacement_mm"] == approx(4.0, rel=0.03)
    assert loose["stress"]["max_von_mises_mpa"] == approx(120.0, rel=0.05)
    parts = by_name(loose)
    assert parts["Top"]["stress"]["max_von_mises_mpa"] == approx(parts["Bottom"]["stress"]["max_von_mises_mpa"], rel=0.03)
    (contact,) = loose["connections"]
    assert contact["kind"] == "contact" and contact["friction"] == 0.0 and contact["force_on"] == "Bottom"
    # the upper beam hands about half the load down, near the tip; nothing along the faces
    assert 45.0 < contact["normal_force_n"] < 65.0 and contact["shear_force_n"] < 2.0
    assert contact["state"] == "partly open" and contact["max_contact_pressure_mpa"] > 0
    assert loose["reaction_force_n"] == approx([0.0, 0.0, 100.0], abs=0.05)
    assert "stabilised" not in loose  # both beams have a fixed face
    assert "contact between Top and Bottom is partly open" in loose["summary"]

    # a pressure along the upper beam instead (q = 0.1 N/mm): q L^4 / (8 E I), again four times, and the lower
    # beam carries half of it through the contact: q L / 2 = 5 N
    args["loads"] = [dict(on(top, plane(top, "z", 10)), pressure=0.01)]
    spread = analyze(run, contacts=[{"between": ["Top", "Bottom"]}], **args)
    theory = 4 * 0.1 * 100.0 ** 4 / (8 * E * 10.0 * 10.0 ** 3 / 12)
    assert spread["displacement"]["max_displacement_mm"] == approx(theory, rel=0.03)
    assert spread["connections"][0]["normal_force_n"] == approx(5.0, rel=0.05)


@needs_solver
def test_pressed_contact_carries_the_force_and_pulled_contact_opens(cubes, run):
    """A cube pressed on another with 1000 N, in contact: the contact carries exactly the force, at
    F / A = 10 MPa, and the stack shortens by about F (2L) / (A E). Pulled the other way the contact opens
    and carries nothing: the upper cube needs its own support, and the lower one stays unloaded."""
    lower, upper = cubes
    base, top = plane(lower, "z", 0), plane(upper, "z", 20)
    out = analyze(run, objects=["Lower", "Upper"], fixed_faces=[on(lower, base)],
                  loads=[dict(on(upper, top), force=1000, direction=[0, 0, -1])], contacts=[{"between": ["Upper", "Lower"]}])
    (contact,) = out["connections"]
    assert contact["kind"] == "contact" and contact["state"] == "closed" and contact["force_on"] == "Lower"
    assert contact["force_n"] == approx([0.0, 0.0, -1000.0], abs=0.01)
    assert contact["normal_force_n"] == approx(1000.0, rel=1e-4) and contact["shear_force_n"] < 0.01
    assert contact["contact_area_mm2"] == approx(100.0, rel=0.01) and contact["touching_area_mm2"] == approx(100.0)
    assert contact["max_contact_pressure_mpa"] == approx(10.0, rel=0.03)
    assert out["displacement"]["vector_mm"][2] == approx(-1000.0 * 20 / (100 * E), rel=0.03)
    assert by_name(out)["Upper"]["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.03)
    assert out["reaction_force_n"] == approx([0.0, 0.0, 1000.0], abs=0.01)
    # held by the contact alone: soft springs, which carry next to nothing
    (soft,) = out["stabilised"]
    assert soft["object"] == "Upper" and soft["springs_carry_percent"] < 0.01
    assert "is closed and carries 1000 N" in out["summary"]

    # pulled apart, the upper cube held at its top and pulled down... up at its sides
    sides = [plane(upper, "x", 0), plane(upper, "x", 10), plane(upper, "y", 0), plane(upper, "y", 10)]
    out = analyze(run, objects=["Lower", "Upper"], fixed_faces=[on(lower, base), on(upper, top)],
                  loads=[dict(on(upper, *sides), force=1000, direction=[0, 0, 1])], contacts=[{"between": ["Lower", "Upper"]}])
    (contact,) = out["connections"]
    assert contact["state"] == "open" and contact["force_size_n"] == 0.0 and contact["contact_area_mm2"] == 0.0
    parts = by_name(out)
    assert parts["Lower"]["stress"] == {"max_von_mises_mpa": 0.0, "note": "the part carries no load"}
    assert parts["Lower"]["safety"]["safety_factor"] is None and parts["Upper"]["safety"]["safety_factor"] > 1
    assert out["safety"]["object"] == "Upper" and out["safety"]["not_rated"] == ["Lower"]
    assert out["reaction_force_n"] == approx([0.0, 0.0, -1000.0], abs=0.01)
    assert "is open: it carries nothing" in out["summary"]

    # pulled off with nothing else to hold it: refused, by name
    text = refused(run, objects=["Lower", "Upper"], fixed_faces=[on(lower, base)],
                   loads=[dict(on(upper, top), force=1000, direction=[0, 0, 1])], contacts=[{"between": ["Lower", "Upper"]}])
    assert "Upper is not held against its loads" in text and "contact with Lower" in text


@needs_solver
def test_named_faces_close_a_gap_under_load(App, doc, run):
    """A cube 0.05 mm above another (more than the tolerance: they do not touch), pressed down with 1000 N
    and in contact at the faces named: it travels the gap, then bears with the whole force. Its top moves
    by the gap plus F (2L) / (A E)."""
    import Part

    lower = part(doc, run, "Lower", Part.makeBox(10, 10, 10))
    upper = part(doc, run, "Upper", Part.makeBox(10, 10, 10, App.Vector(0, 0, 10.05)))
    args = dict(objects=["Lower", "Upper"], fixed_faces=[on(lower, plane(lower, "z", 0))],
                loads=[dict(on(upper, plane(upper, "z", 20.05)), force=1000, direction=[0, 0, -1])])
    assert "Upper and Lower do not touch" in refused(run, contacts=[{"between": ["Upper", "Lower"]}], **args)
    out = analyze(run, contacts=[{"between": ["Upper", "Lower"], "faces_a": [plane(upper, "z", 10.05)],
                                  "faces_b": [plane(lower, "z", 10)]}], **args)
    (contact,) = out["connections"]
    assert contact["state"] == "closed" and "touching_area_mm2" not in contact
    assert contact["normal_force_n"] == approx(1000.0, rel=0.002)  # the soft springs take 0.06 % over the gap
    assert contact["max_contact_pressure_mpa"] == approx(10.0, rel=0.03)
    assert out["displacement"]["vector_mm"][2] == approx(-0.05 - 1000.0 * 20 / (100 * E), rel=0.005)
    assert out["stabilised"][0]["springs_carry_percent"] < 0.2


@needs_solver
def test_friction_holds_a_block_below_mu_n_and_not_above(App, doc, run):
    """A block pressed on a plate with N = 1000 N and pushed sideways with 200 N: with friction 0.3 it
    sticks (200 N < mu N = 300 N), the contact carries 200 N of shear and the plate's support takes the
    same. With 400 N, or without friction, nothing holds it: refused."""
    import Part

    base = part(doc, run, "Base", Part.makeBox(30, 30, 10, App.Vector(-10, -10, 0)))
    block = part(doc, run, "Block", Part.makeBox(10, 10, 5, App.Vector(0, 0, 10)))
    top = plane(block, "z", 15)
    args = dict(objects=["Base", "Block"], fixed_faces=[on(base, plane(base, "z", 0))])

    def loads(sideways):
        return [dict(on(block, top), force=1000, direction=[0, 0, -1]),
                dict(on(block, top), force=sideways, direction=[1, 0, 0])]

    out = analyze(run, loads=loads(200), contacts=[{"between": ["Block", "Base"], "friction": 0.3}], **args)
    (contact,) = out["connections"]
    assert contact["friction"] == 0.3 and contact["touching_area_mm2"] == approx(100.0)
    assert contact["normal_force_n"] == approx(1000.0, rel=1e-3) and contact["shear_force_n"] == approx(200.0, rel=1e-3)
    assert contact["force_n"] == approx([200.0, 0.0, -1000.0], abs=0.2)
    assert contact["friction_used_percent"] == approx(100 * 200.0 / 300.0, rel=0.01)
    assert out["reaction_force_n"] == approx([-200.0, 0.0, 1000.0], abs=0.2)
    assert out["stabilised"][0]["object"] == "Block" and out["stabilised"][0]["springs_carry_percent"] < 0.1
    assert out["displacement"]["max_displacement_mm"] < 0.01  # it stays where it is

    text = refused(run, loads=loads(400), contacts=[{"between": ["Block", "Base"], "friction": 0.3}], **args)
    assert "Block is not held against its loads" in text and "raise the friction" in text
    text = refused(run, loads=loads(200), contacts=[{"between": ["Block", "Base"]}], **args)
    assert "Block is not held against its loads" in text


@needs_solver
def test_a_pin_in_contact_with_its_hole_bears_on_one_side(App, doc, run):
    """A pin through a hub, pushed sideways with 500 N at both ends: the contact carries the 500 N, on the
    side it is pushed to only."""
    import Part

    hub = part(doc, run, "Hub", Part.makeCylinder(15, 10).cut(Part.makeCylinder(5, 10)))
    pin = part(doc, run, "Pin", Part.makeCylinder(5, 30, App.Vector(0, 0, -10)))
    outer = ["Face%d" % (i + 1) for i, f in enumerate(hub.Shape.Faces)
             if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 15) < 1e-6]
    out = analyze(run, objects=["Hub", "Pin"], fixed_faces=[on(hub, *outer)], contacts=[{"between": ["Pin", "Hub"]}],
                  loads=[dict(on(pin, plane(pin, "z", 20), plane(pin, "z", -10)), force=500, direction=[1, 0, 0])])
    (contact,) = out["connections"]
    assert contact["force_on"] == "Hub" and contact["force_n"] == approx([500.0, 0.0, 0.0], abs=0.05)
    assert contact["state"] == "partly open" and contact["contact_area_mm2"] < 0.6 * contact["touching_area_mm2"]
    assert "curved faces" in contact["note"] and "normal_force_n" not in contact
    assert contact["moment_about_mm"][0] > 0.5  # the pressure sits on the +x side of the hole
    assert out["reaction_force_n"] == approx([-500.0, 0.0, 0.0], abs=0.05)
    assert out["stabilised"][0]["object"] == "Pin" and out["stabilised"][0]["springs_carry_percent"] < 0.5


# ----------------------------------------------------------------------
# inputs, assemblies, the plot
# ----------------------------------------------------------------------

@needs_solver
def test_gravity_sliding_supports_and_the_plot(cubes, run):
    """Two bonded cubes on sliding supports under 10 MPa on top: 10 MPa everywhere, shortening p (2L) / E.
    With gravity the supports also take the weight: 2 x 7850 kg/m^3 x 1000 mm^3 x 9.81 = 0.154 N."""
    lower, upper = cubes
    supports = [dict(on(lower, plane(lower, "z", 0)), fix=["z"]), dict(on(lower, plane(lower, "x", 0)), fix=["x"]),
                dict(on(lower, plane(lower, "y", 0)), fix=["y"]), dict(on(upper, plane(upper, "x", 0)), fix=["x"]),
                dict(on(upper, plane(upper, "y", 0)), fix=["y"])]
    res = run.raw("analyze_assembly_stress", objects=["Lower", "Upper"], supports=supports, mesh="coarse",
                  loads=[dict(on(upper, plane(upper, "z", 20)), pressure=10)], view="front")
    assert not res.is_error, res.text
    out = json.loads(res.text)
    for row in out["parts"]:
        assert row["stress"]["max_von_mises_mpa"] == approx(10.0, rel=0.005)
    assert out["displacement"]["vector_mm"][2] == approx(-10.0 * 20 / E, rel=0.005)
    assert out["applied_force_n"] == approx([0.0, 0.0, -1000.0]) and out["equilibrium_error_percent"] < 0.01
    assert out["supports"][0] == "Lower: Face5 (held in z)" or out["supports"][0].startswith("Lower: Face5")
    assert out["loads"] == ["Upper: 10 MPa pressure on Face6"] or out["loads"][0].startswith("Upper: ")
    assert "warnings" not in out or not any("meets" in w for w in out["warnings"])
    images = [b for b in res.content if getattr(b, "media_type", "") == "image/png"]
    assert len(images) == 1 and len(images[0].data) > 5000
    assert out["plot"] == "stress plot of all parts, front view, in the attached image"
    assert set(out["time_s"]) == {"connections", "mesh", "solve", "plot", "total"}

    heavy = analyze(run, objects=["Lower", "Upper"], supports=supports, gravity=True,
                    loads=[dict(on(upper, plane(upper, "z", 20)), pressure=0.001)])
    weight = 2 * 7850e-9 * 1000.0 * 9.81
    assert heavy["reaction_force_n"][2] == approx(0.1 + weight, rel=0.005)
    assert heavy["loads"][-1].startswith("gravity")


@needs_solver
def test_an_assembly_stands_for_its_parts(App, doc, run):
    """The parts of an assembly are links: named by the assembly, by the link or by the part behind it."""
    import Part
    from openfillet.tools import assembly_api as api

    if not api.solver_available(doc):
        pytest.skip("this FreeCAD has no Assembly workbench")
    part(doc, run, "Lower", Part.makeBox(10, 10, 10))
    part(doc, run, "Upper", Part.makeBox(10, 10, 10, App.Vector(0, 0, 10)), "aluminium 6061")
    run("create_assembly", label="Stack")
    lower = run("add_part", source="Lower")["added"]["name"]
    upper = run("add_part", source="Upper")["added"]["name"]
    count = len(doc.Objects)
    out = analyze(run, objects=["Stack"], fixed_faces=[{"object": lower, "faces": ["Face5"]}],
                  loads=[{"object": "Upper", "faces": ["Face6"], "force": 1000, "direction": [0, 0, -1]}])
    assert [p["object"] for p in out["parts"]] == [lower, upper]
    assert out["parts"][0]["material"]["youngs_modulus_gpa"] == 210.0  # the material of the part behind the link
    assert out["parts"][1]["material"]["youngs_modulus_gpa"] < 80.0
    (joint,) = out["connections"]
    assert joint["between"] == [lower, upper] and joint["force_on"] == upper
    assert joint["force_n"] == approx([0.0, 0.0, 1000.0], abs=0.01)  # the lower cube holds the upper one up
    assert joint["normal_force_n"] == approx(1000.0, rel=1e-4)
    assert len(doc.Objects) == count
    # the links themselves work too
    again = analyze(run, objects=[lower, upper], fixed_faces=[{"object": lower, "faces": ["Face5"]}],
                    loads=[{"object": upper, "faces": ["Face6"], "pressure": 10}])
    assert again["connections"][0]["normal_force_n"] == approx(1000.0, rel=1e-4)


def test_refusals_name_the_part_the_object_or_the_face(App, doc, run):
    import Part

    V = App.Vector
    lower = part(doc, run, "Lower", Part.makeBox(10, 10, 10))
    upper = part(doc, run, "Upper", Part.makeBox(10, 10, 10, V(0, 0, 10)))
    part(doc, run, "Far", Part.makeBox(10, 10, 10, V(50, 0, 0)))
    part(doc, run, "Sunk", Part.makeBox(10, 10, 10, V(0, 30, 0)))
    part(doc, run, "Into", Part.makeBox(10, 10, 10, V(0, 30, 9)))
    part(doc, run, "Bare", Part.makeBox(10, 10, 10, V(0, 0, 20)), material=None)
    fixed = [on(lower, plane(lower, "z", 0))]
    load = [dict(on(upper, plane(upper, "z", 20)), force=1000, direction=[0, 0, -1])]
    # a part that touches nothing and has no support
    text = refused(run, objects=["Lower", "Upper", "Far"], fixed_faces=fixed, loads=load)
    assert "Far has no support and touches no other part" in text and "leave it out of objects" in text
    # ... also when the pair is declared free
    text = refused(run, objects=["Lower", "Upper"], fixed_faces=fixed, loads=load, free=[{"between": ["Lower", "Upper"]}])
    assert "Upper has no support and touches no other part" in text
    # ... or when it runs into its neighbour instead of touching it
    text = refused(run, objects=["Lower", "Upper", "Sunk", "Into"], fixed_faces=fixed + [{"object": "Sunk", "faces": ["Face5"]}],
                   loads=load)
    assert "Into has no support" in text and "Into and Sunk overlap (they share 100 mm^3)" in text
    # unknown objects and faces
    assert "no object named 'Nope'" in refused(run, objects=["Lower", "Nope"], fixed_faces=fixed, loads=load)
    text = refused(run, objects=["Lower", "Upper"], fixed_faces=fixed, loads=[dict(load[0], object="Far")])
    assert "loads[1]: 'Far' is not one of the analysed objects (Lower, Upper)" in text
    text = refused(run, objects=["Lower", "Upper"], fixed_faces=[{"object": "Lower", "faces": ["Face9"]}], loads=load)
    assert "Lower: fixed_faces: Face9 does not exist" in text
    text = refused(run, objects=["Lower", "Upper"], fixed_faces=fixed, loads=load, contacts=[{"between": ["Lower", "Far"]}])
    assert "contacts[1]: 'Far' is not one of the analysed objects" in text
    text = refused(run, objects=["Lower", "Upper", "Far"], fixed_faces=fixed + [{"object": "Far", "faces": ["Face5"]}],
                   loads=load, contacts=[{"between": ["Lower", "Far"]}])
    assert "Lower and Far do not touch" in text
    # what is missing
    assert "Use analyze_stress for one solid" in refused(run, objects=["Lower"], fixed_faces=fixed, loads=load)
    assert "no supports" in refused(run, objects=["Lower", "Upper"], loads=load)
    assert "no loads" in refused(run, objects=["Lower", "Upper"], fixed_faces=fixed)
    text = refused(run, objects=["Lower", "Upper", "Bare"], fixed_faces=fixed, loads=load)
    assert "Bare has no material" in text
    doc.addObject("Part::Feature", "Flat").Shape = Part.makePlane(5, 5)
    doc.recompute()
    assert "Flat is not a solid" in refused(run, objects=["Lower", "Flat"], fixed_faces=fixed, loads=load)


# ----------------------------------------------------------------------
# temperature, spinning, the mesh check; bonded parts that ring, buckle or are shaken
# ----------------------------------------------------------------------

E_ALU = 68900.0


def halves(doc, run, material="S235"):
    """A 100 x 10 x 10 mm bar along x, cut in two over its height."""
    import FreeCAD
    import Part

    return (part(doc, run, "Lower", Part.makeBox(100, 10, 5), material),
            part(doc, run, "Upper", Part.makeBox(100, 10, 5, FreeCAD.Vector(0, 0, 5)), material))


def clamped(*objects):
    return [on(o, plane(o, "x", 0)) for o in objects]


@needs_solver
def test_bimetal_strip_curls_when_heated(run, doc):
    import FreeCAD
    import Part

    steel = part(doc, run, "Steel", Part.makeBox(100, 10, 1))
    alu = part(doc, run, "Alu", Part.makeBox(100, 10, 1, FreeCAD.Vector(0, 0, 1)), "aluminium 6061")
    r = analyze(run, objects=["Steel", "Alu"], temperature_change=50, fixed_faces=clamped(steel, alu))
    # Timoshenko (1925): curvature = 6 (a2 - a1) dT (1 + m)^2 / (h (3 (1 + m)^2 + (1 + m n)(m^2 + 1 / (m n))))
    n, h = E / E_ALU, 2.0  # m, the ratio of the thicknesses, is 1
    curvature = 6 * (23.6e-6 - 12e-6) * 50 * 4 / (h * (12 + (1 + n) * (1 + 1 / n)))
    assert r["displacement"]["vector_mm"][2] == approx(-curvature * 100 ** 2 / 2, rel=0.06)  # towards the steel
    assert "temperature change +50 K (all parts)" in r["loads"] and r["equilibrium_error_percent"] < 1


@needs_solver
def test_heated_bars_between_two_walls_press_on_each_other(run, doc):
    import FreeCAD
    import Part

    low = part(doc, run, "Low", Part.makeBox(10, 10, 20))
    high = part(doc, run, "High", Part.makeBox(10, 10, 20, FreeCAD.Vector(0, 0, 20)))
    r = analyze(run, objects=["Low", "High"], temperature_change=50, contacts=[{"between": ["Low", "High"]}],
                supports=[dict(on(low, plane(low, "z", 0)), fix=["z"]), dict(on(high, plane(high, "z", 40)), fix=["z"])])
    # free to widen, held in length: stress = E a dT = 126 MPa in both, and that times the area in the joint
    stress = E * 12e-6 * 50
    joint = r["connections"][0]
    assert joint["state"] == "closed" and joint["force_size_n"] == approx(100 * stress, rel=0.01)
    assert [p["stress"]["max_von_mises_mpa"] for p in r["parts"]] == approx([stress, stress], rel=0.03)


@needs_solver
def test_spinning_bar_of_two_halves_pulls_on_its_joint(run, doc):
    import FreeCAD
    import Part

    inner = part(doc, run, "Inner", Part.makeBox(50, 10, 10, FreeCAD.Vector(0, -5, -5)))
    outer = part(doc, run, "Outer", Part.makeBox(50, 10, 10, FreeCAD.Vector(50, -5, -5)))
    r = analyze(run, objects=["Inner", "Outer"], rotation={"rpm": 3000}, fixed_faces=clamped(inner))
    omega = 3000 * 2 * math.pi / 60
    half = 7850e-12 * 50 * 100  # t
    joint = r["connections"][0]
    pull = joint["force_n"][0] * (1 if joint["force_on"] == "Inner" else -1)
    assert pull == approx(half * omega ** 2 * 75, rel=0.01)  # mass x omega^2 x the outer half's centre
    assert r["reaction_force_n"][0] == approx(-half * omega ** 2 * 100, rel=0.01)  # 25 + 75
    assert outer.Name == "Outer"


@needs_solver
def test_bonded_halves_ring_and_buckle_like_one_bar(run, doc):
    lower, upper = halves(doc, run)
    r = analyze(run, objects=["Lower", "Upper"], analysis="modal", modes=2, excitation_hz=800,
                fixed_faces=clamped(lower, upper))
    # Euler-Bernoulli: 1.875^2 / (2 pi) sqrt(E I / (rho A L^4)) = 835.5 Hz, both ways (a little less with shear)
    assert r["frequencies_hz"] == approx([835.5, 835.5], rel=0.03)
    assert r["summary"].startswith("Lower + Upper: natural frequencies") and r["excitation"]["nearest_mode"] in (1, 2)
    assert r["modes"][0]["object"] in ("Lower", "Upper") and r["modes"][0]["moves_most_at"]
    assert all(int(f[4:]) <= 6 for m in r["modes"] for f in m["moves_most_at"])  # the part's own face numbers
    assert r["connections"][0]["touching_area_mm2"] == 1000 and "force_n" not in r["connections"][0]
    r = analyze(run, objects=["Lower", "Upper"], analysis="buckling", modes=2, fixed_faces=clamped(lower, upper),
                loads=[dict(on(o, plane(o, "x", 100)), force=5000, direction=[-1, 0, 0]) for o in (lower, upper)])
    euler = math.pi ** 2 * E * (10 ** 4 / 12.0) / (4 * 100 ** 2)  # one end free
    assert r["lowest_buckling_factor"] == approx(euler / 10000, rel=0.02)
    assert r["moves_most"]["location_mm"][0] == approx(100, abs=0.01)


@needs_solver
def test_bonded_halves_shaken_at_the_clamp_and_by_a_load(run, doc):
    lower, upper = halves(doc, run)
    r = analyze(run, objects=["Lower", "Upper"], analysis="harmonic", damping=0.05, frequencies_hz=[50],
                frequency_range_hz=[50, 1500], fixed_faces=clamped(lower, upper),
                loads=[dict(on(o, plane(o, "x", 100)), force=50, direction=[0, 0, -1]) for o in (lower, upper)])
    # at the first resonance the first mode's share of the deflection (0.971, beam theory) / (2 x damping)
    assert r["frequency_hz"] == approx(835.5, rel=0.03) and r["mode"] in (1, 2)
    assert r["static"]["max_displacement_mm"] == approx(0.1905, rel=0.02)  # F L^3 / (3 E I)
    assert r["amplification"]["displacement"] == approx(0.971 / (2 * 0.05), rel=0.04)
    assert r["at_frequencies"][0]["max_displacement_mm"] == approx(0.1905 / (1 - (50 / 835.5) ** 2), rel=0.02)
    assert [p["object"] for p in r["parts"]] == ["Lower", "Upper"]
    assert all(p["safety"]["safety_factor"] < 1 for p in r["parts"])  # about 60 MPa x 10 x 3.516 / 3 in both
    assert r["resonances"][0]["object"] in ("Lower", "Upper")
    r = analyze(run, objects=["Lower", "Upper"], analysis="harmonic", frequencies_hz=[20],
                base_acceleration={"g": 2, "direction": [0, 0, 1]}, fixed_faces=clamped(lower, upper))
    sag = 7850e-9 * 9.80665 * 100 * 100 ** 4 / (8 * E * 10 ** 4 / 12.0)  # w L^4 / (8 E I), its own weight
    assert r["at_frequencies"][0]["max_displacement_mm"] == approx(2 * sag, rel=0.03)
    assert r["loads"][0].startswith("supports shaken: base acceleration 2 g") and r["mass_captured_percent"] > 60


@needs_solver
def test_mesh_check_and_what_stress_results_remembers(run, doc):
    import FreeCAD
    import Part

    lower, upper = halves(doc, run)
    r = analyze(run, objects=["Lower", "Upper"], check_convergence=True, fixed_faces=clamped(lower, upper),
                loads=[dict(on(upper, plane(upper, "x", 100)), force=100, direction=[0, 0, -1])])
    c = r["convergence"]
    assert c["compared"] == "peak stress away from the supports and joints" and c["converged"] is True, c
    assert abs(c["displacement_change_percent"]) < 1 and r["mesh"]["nodes"] > c["coarser_mesh"]["nodes"]
    assert "Mesh: converged." in r["summary"]
    analyze(run, objects=["Lower", "Upper"], analysis="modal", modes=1, fixed_faces=clamped(lower, upper))
    back = run("stress_results", object="Upper")  # from any of the parts
    assert back["objects"] == ["Lower", "Upper"] and back["stale"] is False
    assert back["connections"] == r["connections"] and back["convergence"] == c
    assert back["assembly_modal"]["frequencies_hz"][0] == approx(835.5, rel=0.03)
    # fatigue_check reads a part's own analysis, never an assembly's peak (it may be in another part)
    res = run.raw("fatigue_check", object="Upper")
    assert res.is_error and "has no stress" in res.text, res.text
    upper.Shape = Part.makeBox(100, 10, 6, FreeCAD.Vector(0, 0, 5))  # one part changes: the other's result is old
    doc.recompute()
    back = run("stress_results", object="Lower")
    assert back["stale"] is True and "has changed since" in back["note"] and back["assembly_modal"]["stale"] is True


@needs_solver
def test_parts_free_to_slide_do_not_get_a_meaningless_frequency_or_factor(run, doc):
    lower, upper = halves(doc, run)
    floor = [dict(on(lower, plane(lower, "z", 0)), fix=["z"])]
    load = [dict(on(upper, plane(upper, "z", 10)), force=100)]
    for kind in ("modal", "buckling", "harmonic"):
        text = refused(run, objects=["Lower", "Upper"], supports=floor, analysis=kind, loads=load)
        assert "Lower and Upper can still move without bending" in text and "3 of the 6" in text


def test_options_that_do_not_go_together_are_refused(run, doc):
    lower, upper = halves(doc, run)
    base = dict(objects=["Lower", "Upper"], fixed_faces=clamped(lower, upper))
    load = [dict(on(upper, plane(upper, "x", 100)), force=100, direction=[0, 0, -1])]
    contacts = [{"between": ["Lower", "Upper"]}]
    for kind in ("modal", "buckling", "harmonic"):
        text = refused(run, analysis=kind, loads=load, contacts=contacts, **base)
        assert "contacts does not go with a %s analysis" % kind in text
        assert "belongs to a static analysis" in refused(run, analysis=kind, loads=load, temperature_change=9, **base)
    assert "damping does not go with a static analysis" in refused(run, loads=load, damping=0.1, **base)
    assert "steady load does not vibrate" in refused(run, analysis="harmonic", loads=load, gravity=True, **base)
    assert "either loads" in refused(run, analysis="harmonic", **base)
    assert "no loads" in refused(run, analysis="buckling", **base)
    assert "rpm must be positive" in refused(run, loads=load, rotation={"rpm": 0}, **base)
    bare = part(doc, run, "Bare", lower.Shape.copy(), material=None)  # stiff enough, but nothing else is known
    stiff = [{"object": "Bare", "youngs_modulus_gpa": 100, "poisson_ratio": 0.3}]
    base = dict(objects=["Bare", "Upper"], fixed_faces=clamped(bare), materials=stiff)
    assert "thermal expansion: Bare has none" in refused(run, temperature_change=50, **base)
    assert "rotation needs every part's density: Bare has none" in refused(run, rotation={"rpm": 100}, **base)
    assert "a modal analysis needs every part's density: Bare has none" in refused(run, analysis="modal", **base)
