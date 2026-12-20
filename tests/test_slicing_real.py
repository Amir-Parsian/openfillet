"""Slicing with a real slicer installed on this machine (skipped when there is none): a cube and a
two-part assembly through PrusaSlicer's (or OrcaSlicer's) own profiles, without FreeCAD."""

import os
import re
import subprocess
import zipfile

import pytest

from openfillet.slicing import driver, finder, results, threemf

from test_slicing import CUBE_POINTS, CUBE_TRIS, cube

FOUND = finder.candidates()
PRUSA = [s for s in FOUND if s.id == "prusaslicer" and s.profiles]
ORCA = [s for s in FOUND if s.kind == "orca" and s.profiles and not s.appimage]

needs_prusa = pytest.mark.skipif(not PRUSA, reason="PrusaSlicer is not installed")
needs_orca = pytest.mark.skipif(not ORCA, reason="OrcaSlicer (or a fork) is not installed")


def slice_cube(slicer, tmp_path, copies=1, **job):
    work = tmp_path / "work"
    work.mkdir()
    model = str(work / "model.3mf")
    obj = threemf.Object3MF("Cube", [cube()])
    obj.items = threemf.grid(copies, (20, 20), (125, 105))
    threemf.write_3mf(model, [obj])
    p = driver.plan(slicer, driver.Job(model=model, work=str(work), copies=copies, **job))
    code, log = driver.execute(p, timeout=300)
    files, raw = driver.collect(p, code, log)
    return p, files, results.summary(raw, p.density, p.price, p.diameter)


@needs_prusa
def test_prusaslicer_slices_a_cube_for_a_mk4(tmp_path):
    p, files, est = slice_cube(PRUSA[0], tmp_path, printer="Prusa MK4", material="PETG", infill=20)
    assert p.presets["printer"].startswith("Original Prusa MK4") and "PETG" in p.presets["filament"]
    assert files[0].endswith(".bgcode") and os.path.getsize(files[0]) > 1000  # MK4 profiles write binary G-code
    # a 20 mm cube: a few cm³ and a quarter to three quarters of an hour
    assert 2 < est["filament_cm3"] < 6 and 10 * 60 < est["print_time_s"] < 60 * 60
    assert est["filament_g"] == pytest.approx(est["filament_cm3"] * 1.27, rel=0.05) and est["cost"] > 0


@needs_prusa
def test_prusaslicer_copies_take_longer(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, _, one = slice_cube(PRUSA[0], tmp_path / "a", printer="Prusa MINI")
    _, files, three = slice_cube(PRUSA[0], tmp_path / "b", printer="Prusa MINI", copies=3)
    assert os.path.splitext(files[0])[1] in (".gcode", ".bgcode")
    assert three["filament_cm3"] == pytest.approx(3 * one["filament_cm3"], rel=0.05)
    assert three["print_time_s"] > 2 * one["print_time_s"]


@needs_prusa
def test_prusaslicer_reads_an_assembly_as_one_object_with_parts(tmp_path):
    path = str(tmp_path / "asm.3mf")
    top = threemf.Mesh("Lid", [(x, y, z + 20) for x, y, z in CUBE_POINTS], CUBE_TRIS, color=(0, 0, 1))
    threemf.write_3mf(path, [threemf.Object3MF("Box", [cube("Body", color=(1, 0, 0)), top],
                                               [threemf.translation(100, 100, 0)])])
    out = subprocess.run(PRUSA[0].command + ["--info", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True, timeout=120, env=finder.clean_env(), stdin=subprocess.DEVNULL)
    info = dict(re.split(r"\s*=\s*", line, maxsplit=1) for line in out.stdout.splitlines() if "=" in line)
    assert info["number_of_parts"] == "2" and float(info["size_z"]) == pytest.approx(40), out.stdout


@needs_orca
def test_orcaslicer_slices_a_cube(tmp_path):
    s = ORCA[0]
    printer = "Bambu Lab P1S" if s.id == "bambustudio" else "Prusa MK4" if s.id == "orcaslicer" else "Neptune 4"
    _, files, est = slice_cube(s, tmp_path, printer=printer)
    assert any(f.endswith(".gcode") for f in files)
    assert 1 < est["filament_cm3"] < 6 and est["print_time_s"] > 5 * 60


def test_real_bgcode_from_this_machine_reads_back(tmp_path):
    if not PRUSA:
        pytest.skip("PrusaSlicer is not installed")
    _, files, _ = slice_cube(PRUSA[0], tmp_path, printer="Prusa MK4")
    raw = results.read_gcode_summary(files[0])
    assert raw["slicer"] == "PrusaSlicer" and raw["time"] > 0 and raw["filament_mm"] > 0
    assert not zipfile.is_zipfile(files[0])
