"""Bolt preload in analyze_assembly_stress with the real Gmsh and CalculiX, against the VDI 2230 spring model.

Steel: E = 210 000 MPa, nu = 0.3 (S235). Each test states the formula it checks; docs/fem-assembly.md publishes the
errors, also for finer meshes.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile

import pytest
from pytest import approx

from openfillet.tools import fem, fem_tools
from openfillet.tools import fem_assembly as fa
from openfillet.tools import fem_assembly_tools as tools
from openfillet.tools import fem_bolts as fb

from test_fem_assembly_freecad import E, analyze, needs_solver, on, part, plane

F = 20000.0  # N, the preload of the tube joints


def cylinder(App, d, h, z, hole=0.0):
    import Part

    at = App.Vector(0, 0, z)
    solid = Part.makeCylinder(d / 2.0, h, at)
    return solid.cut(Part.makeCylinder(hole / 2.0, h, at)) if hole else solid


def tube_joint(App, doc, run, length, metal="S235"):
    """A 10 mm bolt with an 18 mm head through two tubes (18 x 11 mm, each ``length`` long) into a round nut: the
    tubes are as wide as the head, so their stiffness is E A / l and not that of a pressure cone."""
    bolt = cylinder(App, 10, 2 * length + 10, -2 * length - 10).fuse(cylinder(App, 18, 10, 0)).removeSplitter()
    return (part(doc, run, "Bolt", bolt), part(doc, run, "A", cylinder(App, 18, length, -length, 11), metal),
            part(doc, run, "B", cylinder(App, 18, length, -2 * length, 11), metal),
            part(doc, run, "Nut", cylinder(App, 18, 8, -2 * length - 8, 10)))


def pull(App, doc, run, length, load, **kw):
    bolt, a, b, nut = tube_joint(App, doc, run, length, kw.pop("metal", "S235"))
    args = dict(objects=["Bolt", "A", "B", "Nut"], fixed_faces=[on(nut, plane(nut, "z", -2 * length - 8))],
                bolts=[{"objects": ["Bolt"], "preload": F}], **kw)
    if load:
        args["loads"] = [dict(on(bolt, plane(bolt, "z", 10)), force=load, direction=[0, 0, 1])]
    return analyze(run, **args)


def compliance(row):
    """mm/N of bolt and clamped parts together, from what a micrometre of settling costs."""
    return 1.0e-3 / row["preload_lost_per_um_n"]


SHANK = math.pi / 4.0 * 10.0 ** 2
TUBE = math.pi / 4.0 * (18.0 ** 2 - 11.0 ** 2)


# ----------------------------------------------------------------------
# why the cut is written as equations
# ----------------------------------------------------------------------

KUHN = ((0, 1, 3, 7), (0, 3, 2, 7), (0, 2, 6, 7), (0, 6, 4, 7), (0, 4, 5, 7), (0, 5, 1, 7))


def bar(tetrahedra, native):
    """CalculiX's input for a bar 8 x 8 x 30 mm held at both ends and tightened with 1000 N at a flat section in its
    middle, in bricks or tetrahedra, with *PRE-TENSION SECTION (``native``) or with the equations of fem_bolts."""
    def node(i, j, k):
        return 1 + i + 5 * j + 25 * k

    place = {node(i, j, k): (2.0 * i, 2.0 * j, 3.0 * k) for i in range(5) for j in range(5) for k in range(11)}
    elements = []
    for k in range(10):
        for j in range(4):
            for i in range(4):
                c = [node(i + (q & 1), j + (q >> 1 & 1), k + (q >> 2 & 1)) for q in range(8)]
                if not tetrahedra:
                    elements.append([c[q] for q in (0, 1, 3, 2, 4, 5, 7, 6)])
                    continue
                for tet in KUHN:
                    a, b, d, e = (c[q] for q in tet)
                    edges = [fem._sub(place[n], place[a]) for n in (b, d, e)]
                    flipped = fem._dot(fem._cross(edges[0], edges[1]), edges[2]) < 0
                    elements.append([a, d, b, e] if flipped else [a, b, d, e])
    middle = {n for n, p in place.items() if p[2] == 15.0}
    twin = {} if native else {n: n + 1000 for n in sorted(middle)}
    bolt = fb.Bolt(0, "bar", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 8.0, (0.0, 30.0), 1000.0, cut=fb.Cut(9999, twin, set(), 15))
    faces = fa.CCX_TET_FACES if tetrahedra else ((0, 1, 2, 3), (4, 5, 6, 7))
    surface = []
    for number, el in enumerate(elements, 1):
        below = max(place[n][2] for n in el) <= 15.0
        surface += ["%d,S%d" % (number, f) for f, face in enumerate(faces, 1) if below and all(el[q] in middle for q in face)]
        if not below and min(place[n][2] for n in el) >= 15.0:
            elements[number - 1] = [twin.get(n, n) for n in el]
    out = ["*NODE, NSET=Nall"] + ["%d,%g,%g,%g" % ((n,) + p) for n, p in sorted(place.items())]
    out += ["%d,%g,%g,%g" % ((t,) + place[n]) for n, t in twin.items()] + ["*NODE, NSET=Nref", "9999,0,0,50"]
    out += ["*ELEMENT, TYPE=%s, ELSET=E" % ("C3D4" if tetrahedra else "C3D8")]
    out += ["%d,%s" % (number, ",".join(map(str, el))) for number, el in enumerate(elements, 1)]
    for name, z in (("BASE", 0.0), ("TOP", 30.0)):
        out += ["*NSET, NSET=" + name] + ["%d," % n for n, p in sorted(place.items()) if p[2] == z]
    out += ["*MATERIAL, NAME=M", "*ELASTIC", "210000,0.3", "*SOLID SECTION, ELSET=E, MATERIAL=M"]
    if native:
        out += ["*SURFACE, NAME=CUT, TYPE=ELEMENT"] + surface + ["*PRE-TENSION SECTION, SURFACE=CUT, NODE=9999", "0,0,1"]
    else:
        out += fb.equations([bolt])
    out += ["*BOUNDARY", "BASE,1,3", "TOP,1,3", "*STEP", "*STATIC", "*CLOAD", "9999,1,1000",
            "*NODE PRINT, NSET=TOP, TOTALS=ONLY", "RF", "*END STEP"]
    return "\n".join(out) + "\n"


@needs_solver
def test_calculix_pretension_section_loses_force_in_tetrahedra_and_the_equations_do_not(App):
    """Both ends of the bar must take the 1000 N. If the built-in section ever does in tetrahedra, it can be used."""
    _gmsh, ccx = fem_tools.find_programs(App)

    def force(tetrahedra, native):
        workdir = tempfile.mkdtemp(prefix="openfillet_test_")
        try:
            with open(os.path.join(workdir, "job.inp"), "w") as fh:
                fh.write(bar(tetrahedra, native))
            subprocess.run([ccx, "-i", "job"], cwd=workdir, stdout=subprocess.DEVNULL, timeout=60)
            with open(os.path.join(workdir, "job.dat")) as fh:
                return float(re.search(r"total force.*\n\s*\n(.*)\n", fh.read()).group(1).split()[2])
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    assert force(False, True) == approx(1000.0, rel=1e-4)  # bricks
    assert force(True, False) == approx(1000.0, rel=1e-4)
    assert force(True, True) < 500.0  # 136 N with CalculiX 2.24


# ----------------------------------------------------------------------
# the spring model
# ----------------------------------------------------------------------

@needs_solver
def test_bolt_and_clamped_parts_are_springs_and_share_the_load(App, doc, run):
    """Two joints that differ by 60 mm of length. What head and thread add is the same in both, so the difference
    is exactly that of the springs: l / (E A_shank) of the bolt, l / (E A_tube) of the tubes. The load pulls at the
    head (n = 1), so the bolt takes delta_P / (delta_S + delta_P) of it."""
    short = pull(App, doc, run, 20, 10000.0)
    for name in ("Bolt", "A", "B", "Nut"):
        doc.removeObject(name)
    long = pull(App, doc, run, 50, 10000.0)
    (one,), (two,) = short["bolts"], long["bolts"]
    assert compliance(two) - compliance(one) == approx(60.0 / E * (1 / SHANK + 1 / TUBE), rel=0.01)
    tubes = [compliance(r) * r["bolt_takes_percent"] / 100.0 for r in (one, two)]
    assert tubes[1] - tubes[0] == approx(60.0 / E / TUBE, rel=0.02)
    for res, row in ((short, one), (long, two)):
        force, clamp = row["bolt_force_n"], row["clamping_force_n"]
        assert force["after_tightening"] == approx(F, rel=1e-3) and clamp["after_tightening"] == approx(F, rel=2e-3)
        # balance at the head: the bolt's force is the clamping force plus the load
        assert force["under_load"] == approx(clamp["under_load"] + 10000.0, rel=2e-3)
        assert row["working_load_n"] == approx(10000.0, rel=0.005)
        assert res["reaction_force_n"][2] == approx(-10000.0, rel=0.002)
        joint, = res["joints"]
        assert joint["opens"] == "no" and joint["slips"] is False
    # VDI 2230's whole model, with its 0.4 d for the head, 0.5 d of engaged thread and 0.4 d of nut
    vdi = (100.0 + 1.3 * 10.0) / (E * SHANK) + 100.0 / (E * TUBE)
    assert compliance(two) == approx(vdi, rel=0.05)
    assert two["bolt_takes_percent"] == approx(100.0 * 100.0 / (E * TUBE) / vdi, rel=0.12)


@needs_solver
def test_the_joint_separates_beyond_the_preload_over_one_minus_the_load_factor(App, doc, run):
    """F_sep = F_V / (1 - phi), about 30 kN here. Well above it the bolt carries the whole load."""
    res = pull(App, doc, run, 20, 33000.0)
    row, = res["bolts"]
    joint, = res["joints"]
    assert joint["opens"] == "separated" and any("SEPARATES" in w for w in res["warnings"])
    assert row["bolt_force_n"]["under_load"] == approx(33000.0, rel=2e-3)
    assert row["clamping_force_n"]["under_load"] == approx(0.0, abs=0.01 * F)
    assert "SEPARATES" in res["summary"]


# ----------------------------------------------------------------------
# what a bolt holds, read from the model
# ----------------------------------------------------------------------

def plate(App, doc, run, name, z, height, hole, size=40.0, at=(0.0, 0.0)):
    import Part

    V = App.Vector
    solid = Part.makeBox(size, size, height, V(-size / 2, -size / 2, z))
    return part(doc, run, name, solid.cut(Part.makeCylinder(hole / 2.0, height, V(at[0], at[1], z))))


def standard(App, doc, ctx, name, kind, size, z, length=None, up=False):
    """A standard part on the z axis: a screw with its head's seat at ``z``, pointing down (``up``: up)."""
    from openfillet.tools import standard_parts as sp

    obj, _material = sp._new_part(ctx, sp.part_spec({"type": kind, "size": size, "length": length}), None, name)
    obj.Placement = App.Placement(App.Vector(0, 0, z), App.Rotation(App.Vector(1, 0, 0), 0 if up else 180))
    doc.recompute()
    return obj


def read(ctx, objects, held, bolts, **kw):
    """The analysis as it would be solved: (its bolts, {(part, part): (kind, role, friction)})."""
    job = tools.read_job(ctx, dict(objects=[o.Name for o in objects], bolts=bolts, fixed_faces=[held], **kw))
    label = [i.label for i in job.items]
    return job.bolts, {(label[c.a], label[c.b]): (c.kind, c.role, c.friction) for c in job.active}


def test_a_screw_and_nut_are_read_from_the_standard_parts(App, doc, run, ctx):
    top, low = plate(App, doc, run, "Top", 0, 12, 9), plate(App, doc, run, "Low", -12, 12, 9)
    screw = standard(App, doc, ctx, "Screw", "hex_head_screw", "M8", 12, 35)
    nut = standard(App, doc, ctx, "Nut", "hex_nut", "M8", -12)
    objects, held = [top, low, screw, nut], on(low, plane(low, "x", -20))
    (bolt,), joined = read(ctx, objects, held, [{"objects": ["Screw"], "property_class": "8.8"}])
    assert bolt.axis == approx((0.0, 0.0, -1.0)) and bolt.origin == approx((0.0, 0.0, 12.0))
    assert bolt.free == approx((0.0, 24.0)) and bolt.diameter == approx(8.0)
    assert bolt.preload == approx(18630.0, rel=0.01) and bolt.yield_strength == 640.0 and bolt.nuts == {3}
    assert bolt.threaded_in == [3] and bolt.stack == {0, 1, 3}
    assert joined == {("Screw", "Top"): ("contact", "head", 0.12), ("Screw", "Nut"): ("bonded", "thread", 0.0),
                      ("Top", "Low"): ("contact", "", 0.15), ("Low", "Nut"): ("contact", "", 0.15)}
    _bolts, joined = read(ctx, objects, held, [{"objects": ["Screw"], "preload": 9000}],
                          bonded=[{"between": ["Top", "Low"]}], contacts=[{"between": ["Nut", "Low"], "friction": 0.3}])
    assert joined[("Top", "Low")][0] == "bonded"
    assert [v[2] for k, v in joined.items() if set(k) == {"Low", "Nut"}] == [0.3]


def test_a_tapped_hole_holds_the_thread_although_the_shank_is_thicker(App, doc, run, ctx):
    top, base = plate(App, doc, run, "Top", 0, 12, 9), plate(App, doc, run, "Base", -30, 30, 6.8)
    screw = standard(App, doc, ctx, "Screw", "socket_head_cap_screw", "M8", 12, 25)
    held = on(base, plane(base, "z", -30))
    (bolt,), joined = read(ctx, [top, base, screw], held, [{"objects": ["Screw"], "torque": 20}])
    assert bolt.threaded_in == [1] and not bolt.nuts and bolt.free == approx((0.0, 12.0))
    assert joined[("Screw", "Base")] == ("bonded", "thread", 0.0) and joined[("Top", "Base")][0] == "contact"
    # a hole drawn at the bolt's own diameter under the head is a clearance hole
    snug = plate(App, doc, run, "Snug", 0, 12, 8)
    (bolt,), joined = read(ctx, [snug, base, screw], held, [{"objects": ["Screw"], "torque": 20}])
    assert bolt.threaded_in == [1] and bolt.free == approx((0.0, 12.0))
    assert joined[("Screw", "Snug")] == ("contact", "head", 0.12)
    # without bolts nothing changes: what touches is bonded
    job = tools.read_job(ctx, dict(objects=["Snug", "Base"], fixed_faces=[held], gravity=True))
    assert [c.kind for c in job.active] == ["bonded"] and job.bolts == []


def test_a_rod_between_two_nuts_is_a_bolt(App, doc, run, ctx):
    top, low = plate(App, doc, run, "Top", 0, 12, 9), plate(App, doc, run, "Low", -12, 12, 9)
    rod = standard(App, doc, ctx, "Rod", "threaded_rod", "M8", 22, 44)
    upper = standard(App, doc, ctx, "Upper", "hex_nut", "M8", 12, up=True)
    lower = standard(App, doc, ctx, "Lower", "hex_nut", "M8", -12)
    (bolt,), joined = read(ctx, [top, low, rod, upper, lower], on(low, plane(low, "x", -20)),
                           [{"objects": ["Rod"], "property_class": "8.8"}])
    assert bolt.free == approx((0.0, 24.0)) and bolt.nuts == {3, 4} and bolt.threaded_in == [3, 4]
    assert joined[("Rod", "Upper")][1] == joined[("Rod", "Lower")][1] == "thread"


def test_bolts_that_cannot_be_represented_are_refused(App, doc, run, ctx):
    from openfillet.tools.registry import ToolError

    top, base = plate(App, doc, run, "Top", 0, 12, 9), plate(App, doc, run, "Base", -30, 30, 6.8)
    low = plate(App, doc, run, "Low", -12, 12, 9)
    tapped = plate(App, doc, run, "Tapped", 0, 12, 6.8)
    screw = standard(App, doc, ctx, "Screw", "socket_head_cap_screw", "M8", 12, 25)
    high = standard(App, doc, ctx, "High", "socket_head_cap_screw", "M8", 13, 25)
    rod = standard(App, doc, ctx, "Rod", "threaded_rod", "M8", 10, 30)

    def refuse(objects, message, bolt="Screw", held=base, **entry):
        entry.setdefault("property_class", "8.8")
        with pytest.raises(ToolError, match=message):
            read(ctx, objects, on(held, plane(held, "x", -20)), [dict(objects=[bolt], **entry)])

    refuse([top, low, screw], "nothing holds its thread", held=low)
    refuse([top, base, high], "touches no other part", bolt="High")
    refuse([tapped, base, screw], "threaded into two parts|right up to the head")
    refuse([top, base, rod], "no head .* held at one end only", bolt="Rod")
    refuse([top, base, screw], "above the yield strength", preload=40000)
    refuse([top, base, screw], "is not a M12", size="M12")
    refuse([top, base, screw], "no cylindrical shank", bolt="Top", preload=1000, property_class=None)
    with pytest.raises(ToolError, match="has a support"):
        read(ctx, [top, base, screw], on(screw, "Face1"), [{"objects": ["Screw"], "preload": 1000}])
    # the end of a screw on the bottom of a blind hole
    import Part

    blind = part(doc, run, "Blind", Part.makeBox(40, 40, 30, App.Vector(-20, -20, -30)).cut(
        Part.makeCylinder(3.4, 13, App.Vector(0, 0, -13))))
    refuse([top, blind, screw], "stands on the bottom", held=blind)
    # a modelled helix leaves only crests of the shank
    threaded = doc.addObject("Part::Feature", "Plain")
    threaded.Shape = cylinder(App, 8, 25, -13).fuse(cylinder(App, 13, 8, 12)).removeSplitter()
    doc.recompute()
    made = run("thread", object="Plain", face=next("Face%d" % i for i, f in enumerate(threaded.Shape.Faces, 1)
                                                  if getattr(f.Surface, "Radius", 0) == approx(4.0)),
               size="M8", modeled=True, length=14)
    run("set_material", objects=[made["created"]["name"]], material="steel")
    helix = doc.getObject(made["created"]["name"])
    refuse([top, base, helix], "not round all along", bolt=helix.Name, size="M8")


@needs_solver
def test_warming_tubes_that_expand_more_than_the_bolt_tightens_it(App, doc, run):
    """Delta F = (alpha_tube - alpha_bolt) Delta T l / (delta_S + delta_P)."""
    res = pull(App, doc, run, 50, 0.0, metal="AlMg3", temperature_change=40)
    row, = res["bolts"]
    gain = (24.0e-6 - 12.0e-6) * 40.0 * 100.0 / compliance(row)
    force = row["bolt_force_n"]
    assert force["under_load"] - force["after_tightening"] == approx(gain, rel=0.02)
    assert row["clamping_force_n"]["under_load"] == approx(force["under_load"], rel=1e-3)


# ----------------------------------------------------------------------
# press fits
# ----------------------------------------------------------------------

def pressed(App, doc, run, d, D, length, interference, bore=0.0, stub=0.0, **kw):
    """A shaft in a hub of the same length, both free but for sliding on z = 0, or with ``stub`` mm more shaft
    below that, fixed at its end."""
    shaft = part(doc, run, "Shaft", cylinder(App, d, length + stub, -stub, bore))
    hub = part(doc, run, "Hub", cylinder(App, D, length, 0, d))
    if stub:
        kw["fixed_faces"] = [on(shaft, plane(shaft, "z", -stub))]
    else:
        kw["supports"] = [dict(on(o, plane(o, "z", 0)), fix=["z"]) for o in (shaft, hub)]
    fit = {"between": ["Shaft", "Hub"], "interference": interference}
    return analyze(run, objects=["Shaft", "Hub"], press_fits=[fit], **kw), hub


def lame(d, D, interference, bore=0.0):
    """Steel in steel, free to slide lengthwise (plane stress)."""
    return interference / d * E / ((D * D + d * d) / (D * D - d * d) + (d * d + bore * bore) / (d * d - bore * bore))


@needs_solver
def test_a_press_fit_has_lames_pressure(App, doc, run):
    """A thin disc is in plane stress; in a long hub the bond keeps the lengths equal, which makes the pressure
    1 / (1 - nu^2) times as high, and the hub's stress at its bore follows from that pressure."""
    res, _hub = pressed(App, doc, run, 40, 80, 4, 0.04)
    row, = res["press_fits"]
    assert row["pressure_mpa"]["after_fitting"] == approx(lame(40, 80, 0.04), rel=0.01)
    assert row["friction_holds"]["axial_force_n"] == approx(0.12 * lame(40, 80, 0.04) * math.pi * 40 * 4, rel=0.01)
    for name in ("Shaft", "Hub"):
        doc.removeObject(name)
    res, _hub = pressed(App, doc, run, 20, 40, 80, 0.02, 10)
    row, = res["press_fits"]
    p = lame(20, 40, 0.02, 10) / (1 - 0.3 ** 2)
    assert row["pressure_mpa"]["after_fitting"] == approx(p, rel=0.02)
    assert "slips" not in row  # nothing pulls on it


@needs_solver
def test_spinning_takes_pressure_from_a_fit(App, doc, run):
    """One steel throughout, so the spinning stress is that of a solid disc: sigma_r = (3 + nu) / 8 rho w^2 (R^2 - r^2)."""
    res, _hub = pressed(App, doc, run, 40, 200, 10, 0.04, rotation={"rpm": 9000, "axis": [0, 0, 1]})
    row, = res["press_fits"]
    lost = 3.3 / 8 * 7.85e-9 * (9000 * 2 * math.pi / 60) ** 2 * (100.0 ** 2 - 20.0 ** 2)
    p = row["pressure_mpa"]
    assert p["after_fitting"] - p["under_load"] == approx(lost, rel=0.02)
    assert p["after_fitting"] == approx(lame(40, 200, 0.04), rel=0.02) and row["slips"] is False


@needs_solver
def test_a_press_fit_slips_beyond_its_friction(App, doc, run):
    import Part

    hub = Part.makeCylinder(20, 30).cut(Part.makeCylinder(10, 30))
    rim = ["Face%d" % i for i, f in enumerate(hub.Faces, 1)
           if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 20) < 1e-6]
    load = {"object": "Hub", "faces": rim, "torque": 250, "axis": [0, 0, 1]}
    res, _hub = pressed(App, doc, run, 20, 40, 30, 0.02, stub=10, loads=[load])
    row, = res["press_fits"]
    assert row["torque_n_m"] == approx(250.0, rel=0.01)
    holds = 0.12 * row["pressure_mpa"]["under_load"] * math.pi * 20 * 30 * 10 / 1000.0
    assert row["friction_holds"]["torque_n_m"] == approx(holds, rel=0.01) and holds < 250
    assert row["slips"] is True and "SLIPS" in res["summary"] and any("SLIPS" in w for w in res["warnings"])


def test_fits_that_cannot_be_represented_are_refused(App, doc, run, ctx):
    shaft = part(doc, run, "Shaft", cylinder(App, 20, 30, 0))
    hub = part(doc, run, "Hub", cylinder(App, 40, 30, 0, 20))
    lid = part(doc, run, "Lid", cylinder(App, 40, 5, 30))

    def refused(between, interference, **kw):
        args = dict(objects=["Shaft", "Hub", "Lid"], fixed_faces=[on(shaft, plane(shaft, "z", 0))],
                    press_fits=[{"between": between, "interference": interference}], **kw)
        with pytest.raises(tools.ToolError) as err:
            tools.read_job(ctx, args)
        return str(err.value)

    assert "on the diameter" in refused(["Shaft", "Hub"], 1.0)
    assert "no cylindrical shaft and bore" in refused(["Hub", "Lid"], 0.02)
    assert "also listed in contacts" in refused(["Shaft", "Hub"], 0.02, contacts=[{"between": ["Hub", "Shaft"]}])
    job = tools.read_job(ctx, dict(objects=["Shaft", "Hub", "Lid"], fixed_faces=[on(hub, plane(hub, "z", 0))],
                                   press_fits=[{"between": ["Hub", "Shaft"], "interference": 0.02}]))
    fit, = job.fits
    assert (job.items[fit.inner].label, job.items[fit.outer].label) == ("Shaft", "Hub") and fit.length == approx(30.0)
    assert lid is not None
