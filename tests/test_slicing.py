"""Slicing without FreeCAD: printer table, slicer finder (fake file systems), system profiles, the
slicer's command line and output parsers, the rough estimate, the 3MF writer, and running a slicer
(a fake one here; real ones in test_slicing_real.py)."""

import json
import os
import stat
import struct
import sys
import time
import zipfile

import pytest

from openfillet.slicing import driver, finder, printers, profiles, results, threemf
from openfillet.tools import print_tools

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "slicing")
CUBE_POINTS = [(-10, -10, 0), (10, -10, 0), (10, 10, 0), (-10, 10, 0),
               (-10, -10, 20), (10, -10, 20), (10, 10, 20), (-10, 10, 20)]
CUBE_TRIS = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
             (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]


def cube(name="Cube", dx=0.0, **kw):
    return threemf.Mesh(name, [(x + dx, y, z) for x, y, z in CUBE_POINTS], CUBE_TRIS, **kw)


# ----------------------------------------------------------------------
# printers and filaments
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text, key", [
    ("Prusa MK4", "prusa-mk4"), ("prusa mk4s", "prusa-mk4"), ("Core One", "prusa-core-one"),
    ("Bambu Lab X1 Carbon", "bambu-x1"), ("X1C", "bambu-x1"), ("bambu p1s", "bambu-p1s"), ("A1 mini", "bambu-a1-mini"),
    ("Bambu A1", "bambu-a1"), ("Elegoo Neptune 4 Plus", "elegoo-neptune-4-plus"), ("neptune 4 max", "elegoo-neptune-4-max"),
    ("Neptune 4", "elegoo-neptune-4"), ("Ender 3 V3", "creality-ender-3-v3"), ("ender-3 v3 ke", "creality-ender-3-v3-ke"),
    ("Creality K1 Max", "creality-k1-max"), ("K1", "creality-k1"), ("Voron 2.4 350", "voron-2.4-350"),
    ("voron 2.4", "voron-2.4-300"), ("Voron Trident 250", "voron-2.4-250"),
])
def test_printers_are_found_by_the_names_people_use(text, key):
    assert printers.find_printer(text).key == key


def test_unknown_printers_and_bed_sizes():
    assert printers.find_printer("Makerbot Replicator") is None
    assert printers.find_printer("") is None
    assert printers.find_printer("Prusa MK4").volume == (250, 210, 220)
    assert printers.find_printer("Neptune 4 Plus").volume == (320, 320, 385)
    assert printers.bed_from_shape("0x0,250x0,250x210,0x210") == (250.0, 210.0)
    assert printers.bed_from_shape(["0x0", "256x0", "256x256", "0x256"]) == (256.0, 256.0)
    assert printers.bed_from_shape("-90x-90,90x-90,90x90,-90x90") == (180.0, 180.0)  # centred delta-like beds
    assert printers.bed_from_shape("") is None


@pytest.mark.parametrize("text, key", [("PLA", "PLA"), ("petg", "PETG"), ("PET-G", "PETG"), ("Nylon PA12", "PA"),
                                       ("TPU 95A", "TPU"), ("Prusament PETG Tungsten", "PETG"), ("Generic ABS @PG", "ABS"),
                                       ("polycarbonate", "PC"), ("flex", "TPU"), ("asa", "ASA")])
def test_filaments(text, key):
    assert printers.find_filament(text).key == key


def test_no_bed_size_table_in_dfm():
    """check_printability gets its printers from slicing/printers.py: the table lives in one place."""
    from openfillet.tools import dfm

    assert not hasattr(dfm, "PRINTERS")
    with open(os.path.join(os.path.dirname(dfm.__file__), "dfm_tools.py"), encoding="utf-8") as fh:
        assert "from ..slicing.printers import find_printer" in fh.read()


# ----------------------------------------------------------------------
# PrusaSlicer profiles
# ----------------------------------------------------------------------

def acme():
    bundles = profiles.load_ini_bundles([os.path.join(DATA, "prusa")])
    assert [b.vendor for b in bundles] == ["Acme"]
    return bundles[0]


def test_ini_bundles_flatten_inheritance_and_skip_templates_and_resin_printers():
    b = acme()
    assert sorted(b.names("printer")) == ["Acme A1 0.4 nozzle", "Acme A1 0.6 nozzle"]  # no *common*, no SLA
    flat = b.flatten("print", "0.20mm STRONG @A1")  # inherits a named preset, which inherits a template
    assert flat["perimeters"] == "4" and flat["layer_height"] == "0.2" and flat["fill_density"] == "15%"
    with pytest.raises(profiles.ProfileError):
        b.flatten("print", "nope")


def test_ini_inherit_loops_are_refused():
    b = profiles.IniBundle({"print:a": {"inherits": "b"}, "print:b": {"inherits": "a"}})
    with pytest.raises(profiles.ProfileError, match="loop"):
        b.flatten("print", "a")


@pytest.mark.parametrize("cond, expected", [
    ("printer_notes=~/.*PRINTER_MODEL_A1.*/", True),
    ("printer_notes=~/.*PRINTER_MODEL_B2.*/", False),
    ("printer_notes!~/.*PRINTER_MODEL_B2.*/", True),
    ("nozzle_diameter[0]==0.4", True),
    ("nozzle_diameter[0]!=0.4", False),
    ("nozzle_diameter[0]>0.3 and nozzle_diameter[0]<0.5", True),
    ("printer_model==\"A1\" or printer_model==\"A2\"", True),
    ("not (printer_model==\"A1\")", False),
    ("(printer_notes=~/.*MODEL_B2.*/ or printer_notes=~/.*MODEL_A1.*/) and nozzle_diameter[0]==0.4", True),
])
def test_compatibility_conditions(cond, expected):
    printer = acme().flatten("printer", "Acme A1 0.4 nozzle")
    assert profiles.compatible({"compatible_printers_condition": cond}, printer, "Acme A1 0.4 nozzle") is expected


def test_compatible_printers_list_wins_and_unreadable_conditions_count_as_compatible():
    p = {"printer_model": "A1"}
    assert profiles.compatible({"compatible_printers": '"Acme A1 0.4 nozzle";"Other"'}, p, "Acme A1 0.4 nozzle")
    assert not profiles.compatible({"compatible_printers": '"Other"'}, p, "Acme A1 0.4 nozzle")
    assert profiles.compatible({"compatible_printers_condition": "some_function(1) ++"}, p, "x")


def test_choosing_presets_for_a_printer():
    b = acme()
    printer = profiles.match_printer(b.names("printer"), "acme a1")
    assert printer == "Acme A1 0.4 nozzle"
    assert profiles.match_printer(b.names("printer"), "acme a1", nozzle=0.6) == "Acme A1 0.6 nozzle"
    assert profiles.match_printer(b.names("printer"), "acme a1", nozzle=0.8) is None
    assert profiles.match_printer(b.names("printer"), "Prusa MK4") is None
    prints, fils = profiles.bundle_choices(b, printer)
    assert set(prints) == {"0.10mm DETAIL @A1", "0.15mm NORMAL @A1", "0.20mm NORMAL @A1", "0.20mm STRONG @A1"}
    assert "Other PLA @B2" not in fils and fils["Acme PETG @A1"] == "PETG"
    default = "0.20mm NORMAL @A1"
    assert profiles.choose_print(prints, default, None) == default
    assert profiles.choose_print(prints, default, 0.2) == default
    assert profiles.choose_print(prints, default, 0.12) == "0.10mm DETAIL @A1"
    assert profiles.choose_print(prints, default, 0.16) == "0.15mm NORMAL @A1"
    assert profiles.choose_filament(fils, "Acme PLA @A1", None) == "Acme PLA @A1"
    assert profiles.choose_filament(fils, "Acme PLA @A1", "petg") == "Acme PETG @A1"  # written like the default
    assert profiles.choose_filament(fils, "Acme PLA @A1", "ABS") == "Generic ABS @A1"
    assert profiles.choose_filament(fils, "Acme PLA @A1", "nylon") == "Generic PA @A1"  # not the carbon-filled one
    assert profiles.choose_filament(fils, "Acme PLA @A1", "PA-CF") == "Acme PA-CF @A1"
    assert profiles.choose_filament(fils, "Acme PLA @A1", "Acme PETG @A1") == "Acme PETG @A1"
    with pytest.raises(profiles.ProfileError, match="no TPU filament"):
        profiles.choose_filament(fils, "Acme PLA @A1", "TPU")
    with pytest.raises(profiles.ProfileError, match="unknown material"):
        profiles.choose_filament(fils, "Acme PLA @A1", "unobtainium")


def test_prusa_config_is_complete_and_never_runs_programs(tmp_path):
    b = acme()
    cfg = profiles.prusa_config(b, "Acme A1 0.4 nozzle", "0.20mm NORMAL @A1", "Acme PLA @A1")
    assert cfg["post_process"] == ""
    assert "inherits" not in cfg and cfg["bed_shape"] == "0x0,250x0,250x210,0x210"
    assert cfg["printer_settings_id"] == "Acme A1 0.4 nozzle" and cfg["filament_type"] == "PLA"
    path = str(tmp_path / "c.ini")
    profiles.write_ini(cfg, path)
    assert profiles.read_user_ini(path)["layer_height"] == "0.2"


def test_user_configs_lose_post_processing(tmp_path):
    ini = tmp_path / "my.ini"
    ini.write_text("layer_height = 0.25\npost_process = rm -rf ~\nprinter_technology = FFF\n", encoding="utf-8")
    assert profiles.read_user_ini(str(ini)) == {"layer_height": "0.25", "post_process": "", "printer_technology": "FFF"}
    project = tmp_path / "project.3mf"
    with zipfile.ZipFile(str(project), "w") as zf:
        zf.writestr("Metadata/Slic3r_PE.config", "; layer_height = 0.3\n; post_process = evil\n")
    assert profiles.read_user_ini(str(project)) == {"layer_height": "0.3", "post_process": ""}
    with zipfile.ZipFile(str(tmp_path / "plain.3mf"), "w") as zf:
        zf.writestr("3D/3dmodel.model", "<model/>")
    with pytest.raises(profiles.ProfileError, match="no PrusaSlicer configuration"):
        profiles.read_user_ini(str(tmp_path / "plain.3mf"))
    (tmp_path / "notes.txt").write_text("hello\n", encoding="utf-8")
    with pytest.raises(profiles.ProfileError, match="does not look like"):
        profiles.read_user_ini(str(tmp_path / "notes.txt"))
    js = tmp_path / "p.json"
    js.write_text(json.dumps({"type": "process", "post_process": ["evil"]}), encoding="utf-8")
    assert profiles.read_user_json(str(js))["post_process"] == []


# ----------------------------------------------------------------------
# OrcaSlicer profiles
# ----------------------------------------------------------------------

def test_json_profiles_flatten_across_vendors():
    store = profiles.JsonProfiles(os.path.join(DATA, "orca"))
    assert store.names("printer") == ["Acme X2 0.4 nozzle"]  # templates are not instantiable
    m = store.flatten("printer", "Acme X2 0.4 nozzle")
    assert m["printable_height"] == "250" and m["default_print_profile"] == "0.20mm Standard @Acme X2"
    f = store.flatten("filament", "Acme PLA @X2")  # inherits from the Library vendor
    assert f["filament_diameter"] == ["1.75"] and f["filament_density"] == ["1.24"]
    prints, fils = profiles.json_choices(store, "Acme X2 0.4 nozzle")
    assert prints == {"0.20mm Standard @Acme X2": 0.2, "0.12mm Fine @Acme X2": 0.12}
    assert fils == {"Acme PLA @X2": "PLA", "Acme PETG @X2": "PETG", "Generic ABS": "ABS"}
    preset = profiles.orca_preset(store, "printer", "Acme X2 0.4 nozzle")
    assert preset["post_process"] == [] and preset["inherits"] == "" and preset["from"] == "User"
    assert preset["printer_settings_id"] == "Acme X2 0.4 nozzle" and "instantiation" not in preset


def test_json_profiles_without_vendor_indexes(tmp_path):
    folder = tmp_path / "Vendor" / "machine"
    folder.mkdir(parents=True)
    (folder / "Thing.json").write_text(json.dumps({"type": "machine", "name": "Thing"}), encoding="utf-8")
    store = profiles.JsonProfiles(str(tmp_path))
    assert store.names("printer") == ["Thing"]


# ----------------------------------------------------------------------
# finding slicers (fake file systems)
# ----------------------------------------------------------------------

def program(path, text="#!/bin/sh\nexit 0\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.mark.parametrize("path, fid", [
    ("/usr/bin/prusa-slicer", "prusaslicer"), ("C:/Program Files/Prusa3D/PrusaSlicer/prusa-slicer-console.exe", "prusaslicer"),
    ("/home/me/Applications/PrusaSlicer-2.8.1+linux-x64-newer-distros-GTK3-202409181416.AppImage", "prusaslicer"),
    ("/Applications/OrcaSlicer.app", "orcaslicer"), ("/home/me/Downloads/OrcaSlicer_Linux_AppImage_V2.2.0.AppImage", "orcaslicer"),
    ("/home/me/Downloads/Bambu_Studio_linux_ubuntu-v01.09.07.52.AppImage", "bambustudio"),
    ("C:/Program Files/Bambu Studio/bambu-studio.exe", "bambustudio"), ("/opt/ElegooSlicer/bin/elegoo-slicer", "elegooslicer"),
    ("/usr/bin/CuraEngine", "cura"), ("C:/Program Files/UltiMaker Cura 5.7.1/CuraEngine.exe", "cura"),
    ("/usr/bin/freecad", None),
])
def test_family_of(path, fid):
    assert finder.family_of(path) == fid


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX program files")
def test_finds_slicers_on_path_and_in_standard_places(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # a package: /usr-like prefix with bin/prusa-slicer and share/PrusaSlicer/profiles
    prefix = tmp_path / "usr"
    program(str(prefix / "bin" / "prusa-slicer"))
    (prefix / "share" / "PrusaSlicer" / "profiles").mkdir(parents=True)
    (prefix / "share" / "PrusaSlicer" / "profiles" / "PrusaResearch.ini").write_text("[vendor]\n", encoding="utf-8")
    # an AppImage in ~/Applications and an unpacked OrcaSlicer we made earlier
    program(str(home / "Applications" / "OrcaSlicer_Linux_V2.2.0.AppImage"))
    unpacked = tmp_path / "cache" / "openfillet" / "slicers" / "Bambu_Studio_linux-1-2"
    program(str(unpacked / "AppRun"))
    (unpacked / "resources" / "profiles").mkdir(parents=True)
    (unpacked / "resources" / "profiles" / "BBL.json").write_text("{}", encoding="utf-8")
    # a program in the projects folder is never used
    projects = tmp_path / "projects"
    program(str(projects / "bin" / "orca-slicer"))
    env = {"PATH": os.pathsep.join([str(projects / "bin"), "relative/bin", str(prefix / "bin")]),
           "XDG_CACHE_HOME": str(tmp_path / "cache")}
    found = [s for s in finder.candidates(environ=env, platform="linux", exclude=[str(projects)])
             if s.command[0].startswith(str(tmp_path))]  # not a slicer installed on this machine
    by_id = {s.id: s for s in found}
    assert by_id["prusaslicer"].command == [str(prefix / "bin" / "prusa-slicer")]
    assert by_id["prusaslicer"].profiles == str(prefix / "share" / "PrusaSlicer" / "profiles")
    assert by_id["prusaslicer"].source == "on PATH"
    assert by_id["orcaslicer"].appimage.endswith("OrcaSlicer_Linux_V2.2.0.AppImage")
    assert by_id["bambustudio"].command == [str(unpacked / "AppRun")]
    assert by_id["bambustudio"].profiles == str(unpacked / "resources" / "profiles")
    assert not any(str(projects) in s.command[0] for s in found)
    assert [s.id for s in found] == ["prusaslicer", "orcaslicer", "bambustudio"]  # in the families' order
    assert finder.candidates(environ=env, platform="linux", only="cura") == []


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX program files")
def test_finds_macos_app_bundles(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    app = home / "Applications" / "OrcaSlicer.app"
    program(str(app / "Contents" / "MacOS" / "OrcaSlicer"))
    (app / "Contents" / "Resources" / "profiles").mkdir(parents=True)
    (app / "Contents" / "Resources" / "profiles" / "OrcaFilamentLibrary.json").write_text("{}", encoding="utf-8")
    found = finder.candidates(environ={"PATH": ""}, platform="darwin")
    assert [(s.id, s.command[0]) for s in found] == [("orcaslicer", str(app / "Contents" / "MacOS" / "OrcaSlicer"))]
    assert found[0].profiles.endswith(os.path.join("Contents", "Resources", "profiles"))


def test_profiles_path_is_spelt_as_on_disk(tmp_path, monkeypatch):
    """On a case-insensitive disk (macOS, Windows) 'resources/profiles' also opens 'Resources': report the real name."""
    contents = tmp_path / "OrcaSlicer.app" / "Contents"
    exe = contents / "MacOS" / "OrcaSlicer"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    (contents / "Resources" / "profiles").mkdir(parents=True)

    def insensitive(path, kind):  # as the disk would answer
        return path.lower() == str(contents / "Resources" / "profiles").lower()

    monkeypatch.setattr(finder, "_has_profiles", insensitive)
    assert finder.profiles_dir(str(exe), "orcaslicer") == str(contents / "Resources" / "profiles")


def test_finds_windows_installations(tmp_path):
    pf = tmp_path / "Program Files"
    exe = program(str(pf / "Prusa3D" / "PrusaSlicer" / "prusa-slicer-console.exe"))
    (pf / "Prusa3D" / "PrusaSlicer" / "resources" / "profiles").mkdir(parents=True)
    (pf / "Prusa3D" / "PrusaSlicer" / "resources" / "profiles" / "PrusaResearch.ini").write_text("", encoding="utf-8")
    program(str(pf / "UltiMaker Cura 5.7.1" / "CuraEngine.exe"))
    (pf / "UltiMaker Cura 5.7.1" / "share" / "cura" / "resources" / "definitions").mkdir(parents=True)
    (pf / "UltiMaker Cura 5.7.1" / "share" / "cura" / "resources" / "definitions" / "x.def.json").write_text(
        "{}", encoding="utf-8")
    found = finder.candidates(environ={"PATH": "", "ProgramFiles": str(pf)}, platform="win32")
    assert [s.id for s in found] == ["prusaslicer", "cura"]
    assert found[0].command == [exe] and found[0].profiles.endswith(os.path.join("resources", "profiles"))
    assert found[1].profiles.endswith("definitions")


def test_the_environment_variable_names_one_slicer(tmp_path):
    exe = program(str(tmp_path / "OrcaSlicer" / "orca-slicer"))
    env = {"PATH": "", finder.ENV_VAR: str(tmp_path / "OrcaSlicer")}
    found = finder.candidates(environ=env, platform="linux")
    assert [(s.id, s.command, s.source) for s in found] == [("orcaslicer", [exe], "$" + finder.ENV_VAR)]
    assert finder.candidates(environ={"PATH": "", finder.ENV_VAR: str(tmp_path / "nothing")}) == []


def test_slicers_run_without_freecads_libraries(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/freecad/usr/lib")
    monkeypatch.setenv("PYTHONHOME", "/opt/freecad/usr")
    monkeypatch.setenv("KEEP_ME", "1")
    env = finder.clean_env({"X": "y"})
    assert "LD_LIBRARY_PATH" not in env and "PYTHONHOME" not in env and env["KEEP_ME"] == "1" and env["X"] == "y"


def test_install_advice_names_download_pages_and_packages():
    text = finder.not_found_message()
    assert text.startswith("No slicer was found") and "apt install prusa-slicer" in text
    assert "github.com/SoftFever/OrcaSlicer/releases" in text and finder.ENV_VAR in text
    assert finder.not_found_message("orcaslicer").startswith("OrcaSlicer was not found")


# ----------------------------------------------------------------------
# planning a slice
# ----------------------------------------------------------------------

def fake_slicer(fid, profiles_dir, tmp_path):
    return finder.Slicer(fid, [str(tmp_path / "slicer")], str(tmp_path / "slicer"), "test", profiles_dir)


def test_prusa_plan(tmp_path):
    s = fake_slicer("prusaslicer", os.path.join(DATA, "prusa"), tmp_path)
    job = driver.Job(model=str(tmp_path / "m.3mf"), work=str(tmp_path), printer="Acme A1", material="PETG",
                     layer_height=0.15, infill=40, supports="build_plate", filament_price=30)
    p = driver.plan(s, job)
    assert p.presets == {"printer": "Acme A1 0.4 nozzle", "print": "0.15mm NORMAL @A1", "filament": "Acme PETG @A1"}
    ini = os.path.join(str(tmp_path), "config.ini")
    assert p.argv == [s.command[0], "--load", ini, "--export-gcode", "--output",
                      os.path.join(str(tmp_path), "output.gcode"), job.model]
    cfg = profiles.read_user_ini(ini)
    assert cfg["fill_density"] == "40%" and cfg["support_material"] == "1" and cfg["support_material_buildplate_only"] == "1"
    assert cfg["layer_height"] == "0.15" and cfg["post_process"] == "" and cfg["filament_cost"] == "30"
    assert p.build_volume == [250.0, 210.0, 220.0] and p.density == 1.27 and p.price == 30
    assert p.settings == {"layer_height": 0.15, "infill": "40%", "supports": "build_plate", "nozzle": 0.4,
                          "walls": 2, "brim": 0.0}


def test_walls_and_brim_reach_every_slicer(tmp_path):
    # the wall count and brim that plan_print recommends, in each slicer's own words
    def work(name):
        d = tmp_path / name
        d.mkdir()
        return str(d)

    s = fake_slicer("prusaslicer", os.path.join(DATA, "prusa"), tmp_path)
    p = driver.plan(s, driver.Job(model="m.3mf", work=work("p"), printer="Acme A1", walls=4, brim=8))
    cfg = profiles.read_user_ini(os.path.join(p.work, "config.ini"))
    assert cfg["perimeters"] == "4" and cfg["brim_width"] == "8"
    assert p.settings["walls"] == 4 and p.settings["brim"] == 8
    p = driver.plan(s, driver.Job(model="m.3mf", work=work("p0"), printer="Acme A1", brim=0))
    assert profiles.read_user_ini(os.path.join(p.work, "config.ini"))["brim_width"] == "0" and p.settings["brim"] == 0
    # a profile that turns the brim off by its type gets one when a width is asked for
    ini = tmp_path / "nobrim.ini"
    ini.write_text("printer_technology = FFF\nlayer_height = 0.2\nbrim_type = no_brim\nbrim_width = 3\n"
                   "perimeters = 3\n", encoding="utf-8")
    plain = fake_slicer("prusaslicer", "", tmp_path)
    kept = driver.plan(plain, driver.Job(model="m.3mf", work=work("k"), config=str(ini)))
    assert kept.settings["walls"] == 3 and kept.settings["brim"] == 0  # the profile's own, untouched
    asked = driver.plan(plain, driver.Job(model="m.3mf", work=work("a"), config=str(ini), brim=5))
    cfg = profiles.read_user_ini(os.path.join(asked.work, "config.ini"))
    assert cfg["brim_type"] == "outer_only" and cfg["brim_width"] == "5" and asked.settings["brim"] == 5

    s = fake_slicer("orcaslicer", os.path.join(DATA, "orca"), tmp_path)
    p = driver.plan(s, driver.Job(model="m.3mf", work=work("o"), printer="Acme X2", walls=3, brim=5))
    with open(os.path.join(p.work, "process.json"), encoding="utf-8") as fh:
        process = json.load(fh)
    assert process["wall_loops"] == "3" and process["brim_type"] == "outer_only" and process["brim_width"] == "5"
    assert p.settings["walls"] == 3 and p.settings["brim"] == 5
    p = driver.plan(s, driver.Job(model="m.3mf", work=work("o0"), printer="Acme X2", brim=0))
    with open(os.path.join(p.work, "process.json"), encoding="utf-8") as fh:
        assert json.load(fh)["brim_type"] == "no_brim"
    assert p.settings["brim"] == 0

    s = fake_slicer("cura", os.path.join(DATA, "cura", "definitions"), tmp_path)
    p = driver.plan(s, driver.Job(model="m.stl", work=work("c"), printer="Acme C3", walls=3, brim=6))
    assert {"wall_line_count=3", "adhesion_type=brim", "brim_width=6"} <= set(p.argv)
    assert p.settings["walls"] == 3 and p.settings["brim"] == 6
    p = driver.plan(s, driver.Job(model="m.stl", work=work("c0"), printer="Acme C3"))
    assert not [a for a in p.argv if a.startswith(("wall_line_count", "adhesion_type", "brim_width"))]


def test_similar_printer_names_for_errors():
    names = ["Creality Ender-3 V2 (0.4 mm nozzle)", "Creality Ender-5", "Zonestar Z6", "Voron_v2_300 0.4 nozzle",
             "Voron_v0 0.4 nozzle", "Papapiu N1S"]
    close = driver.similar_names("Ender 3 V3", names)
    assert close == ["Creality Ender-3 V2 (0.4 mm nozzle)", "Creality Ender-5"]  # not 'Zonestar Z6' or 'Voron_v0'
    assert driver.similar_names("Bambu P1S", names) == []  # nothing that shares a word, nothing spelled alike
    assert profiles.match_printer(names, "Voron 2.4 300") == "Voron_v2_300 0.4 nozzle"  # PrusaSlicer's name for it


def test_prusa_plan_fills_in_density_and_price_and_errors(tmp_path):
    s = fake_slicer("prusaslicer", os.path.join(DATA, "prusa"), tmp_path)
    p = driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Acme A1", material="ABS"))
    assert p.density == 1.04 and p.price == 22.0  # the profile's cost is 0: the table's price
    with pytest.raises(driver.SliceError, match="thicker than Acme A1 0.4 nozzle allows"):
        driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Acme A1", layer_height=0.35))
    with pytest.raises(driver.SliceError, match="no profile for the printer 'Prusa MK4'"):
        driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Prusa MK4"))
    with pytest.raises(driver.SliceError, match="say which printer"):
        driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path)))
    with pytest.raises(driver.SliceError, match="no TPU filament profile"):
        driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Acme A1", material="TPU"))


def test_prusa_plan_with_a_user_config(tmp_path):
    s = fake_slicer("prusaslicer", "", tmp_path)
    with pytest.raises(driver.SliceError, match="Export Config"):
        driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="X"))
    ini = tmp_path / "mine.ini"
    ini.write_text("printer_technology = FFF\nlayer_height = 0.2\nbinary_gcode = 1\nprinter_settings_id = My MK4\n"
                   "bed_shape = 0x0,250x0,250x210,0x210\nmax_print_height = 220\npost_process = /bin/evil\n",
                   encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    p = driver.plan(s, driver.Job(model="m.3mf", work=str(work), config=str(ini), infill=25))
    assert p.output_ext == ".bgcode" and p.presets == {"config": "mine.ini"} and p.build_volume == [250, 210, 220]
    cfg = profiles.read_user_ini(str(work / "config.ini"))
    assert cfg["post_process"] == "" and cfg["fill_density"] == "25%"
    assert p.commands == {"pause": "M601", "color_change": "M600"}
    # pauses go into text G-code, so the binary profile writes text
    p = driver.plan(s, driver.Job(model="m.3mf", work=str(work), config=str(ini), text_gcode=True))
    assert p.output_ext == ".gcode" and profiles.read_user_ini(str(work / "config.ini"))["binary_gcode"] == "0"


def test_orca_plan(tmp_path):
    s = fake_slicer("orcaslicer", os.path.join(DATA, "orca"), tmp_path)
    job = driver.Job(model="m.3mf", work=str(tmp_path), printer="Acme X2", material="PETG", layer_height=0.12,
                     infill=20, supports="auto", copies=3)
    p = driver.plan(s, job)
    assert p.presets == {"printer": "Acme X2 0.4 nozzle", "print": "0.12mm Fine @Acme X2", "filament": "Acme PETG @X2"}
    out = os.path.join(str(tmp_path), "out")
    m, pr, f = (os.path.join(str(tmp_path), n + ".json") for n in ("machine", "process", "filament"))
    assert p.argv == [s.command[0], "--slice", "0", "--arrange", "1", "--outputdir", out,
                      "--load-settings", "%s;%s" % (m, pr), "--load-filaments", f, "m.3mf"]
    with open(pr, encoding="utf-8") as fh:
        process = json.load(fh)
    assert process["layer_height"] == "0.12" and process["sparse_infill_density"] == "20%"
    assert process["enable_support"] == "1" and process["support_type"] == "normal(auto)"
    with open(m, encoding="utf-8") as fh:
        assert json.load(fh)["post_process"] == []
    assert p.build_volume == [256.0, 256.0, 250.0] and p.density == 1.27 and p.price == 22.0
    abs_plan = driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Acme X2", material="ABS"))
    assert abs_plan.presets["filament"] == "Generic ABS" and abs_plan.density == 1.04  # library profile, density 0
    with pytest.raises(driver.SliceError, match="thicker"):
        driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Acme X2", layer_height=0.3))


def test_orca_plan_for_bambu_printers_also_makes_a_gcode_3mf(tmp_path):
    root = tmp_path / "profiles"
    (root / "BBL" / "machine").mkdir(parents=True)
    (root / "BBL" / "process").mkdir()
    (root / "BBL" / "filament").mkdir()
    (root / "BBL.json").write_text(json.dumps({
        "machine_list": [{"name": "Bambu Lab P1S 0.4 nozzle", "sub_path": "machine/p1s.json"}],
        "process_list": [{"name": "0.20mm Standard @BBL P1S", "sub_path": "process/std.json"}],
        "filament_list": [{"name": "Bambu PLA Basic @BBL P1S", "sub_path": "filament/pla.json"}]}), encoding="utf-8")
    (root / "BBL" / "machine" / "p1s.json").write_text(json.dumps({
        "name": "Bambu Lab P1S 0.4 nozzle", "printable_area": ["0x0", "256x0", "256x256", "0x256"],
        "printable_height": "250", "default_print_profile": "0.20mm Standard @BBL P1S",
        "default_filament_profile": ["Bambu PLA Basic @BBL P1S"]}), encoding="utf-8")
    (root / "BBL" / "process" / "std.json").write_text(json.dumps({
        "name": "0.20mm Standard @BBL P1S", "layer_height": "0.2",
        "compatible_printers": ["Bambu Lab P1S 0.4 nozzle"]}), encoding="utf-8")
    (root / "BBL" / "filament" / "pla.json").write_text(json.dumps({
        "name": "Bambu PLA Basic @BBL P1S", "filament_type": ["PLA"],
        "compatible_printers": ["Bambu Lab P1S 0.4 nozzle"]}), encoding="utf-8")
    s = fake_slicer("bambustudio", str(root), tmp_path)
    p = driver.plan(s, driver.Job(model="m.3mf", work=str(tmp_path), printer="Bambu P1S"))
    assert p.gcode_3mf and p.argv[-3:] == ["--export-3mf", "plate.gcode.3mf", "m.3mf"]
    assert p.presets["printer"] == "Bambu Lab P1S 0.4 nozzle"


def test_cura_plan(tmp_path):
    s = fake_slicer("cura", os.path.join(DATA, "cura", "definitions"), tmp_path)
    p = driver.plan(s, driver.Job(model="m.stl", work=str(tmp_path), printer="Acme C3", supports="build_plate",
                                  infill=30))
    assert p.argv[:5] == [s.command[0], "slice", "-v", "-j", os.path.join(DATA, "cura", "definitions", "acme_c3.def.json")]
    assert "support_type=buildplate" in p.argv and "infill_sparse_density=30" in p.argv
    assert p.argv[-4:] == ["-l", "m.stl", "-o", os.path.join(str(tmp_path), "output.gcode")]
    assert "-e0" in p.argv and p.build_volume == [220.0, 220.0, 250.0]
    assert p.env["CURA_ENGINE_SEARCH_PATH"].split(os.pathsep)[0].endswith("definitions")
    assert p.notes


# ----------------------------------------------------------------------
# running a slicer (a fake one: a Python script)
# ----------------------------------------------------------------------

FAKE = r'''
import sys, time, os
args = sys.argv[1:]
mode = args[0]
out = args[args.index("--output") + 1] if "--output" in args else None
if mode == "ok":
    print("Slicing result exported")
    with open(out, "w") as fh:
        fh.write("; generated by PrusaSlicer 2.8.1 on today\nG1 X1\n; filament used [mm] = 1000\n"
                 "; filament used [cm3] = 2.41\n; total filament used [g] = 0\n"
                 "; estimated printing time (normal mode) = 1h 2m 3s\n")
elif mode == "fail":
    print("Loading model")
    print("Error: Objects could not fit on the bed")
    sys.exit(1)
elif mode == "slow":
    time.sleep(30)
'''


def fake_plan(tmp_path, mode):
    script = tmp_path / "fake_slicer.py"
    script.write_text(FAKE, encoding="utf-8")
    s = finder.Slicer("prusaslicer", [sys.executable, str(script)], "fake", "test")
    argv = s.command + [mode, "--output", str(tmp_path / "output.gcode")]
    return driver.Plan(s, argv, str(tmp_path), ".gcode", density=1.24, price=20.0)


def test_running_and_reading_a_slicer(tmp_path):
    p = fake_plan(tmp_path, "ok")
    code, out = driver.execute(p, timeout=60)
    files, raw = driver.collect(p, code, out)
    assert code == 0 and "exported" in out and files == [str(tmp_path / "output.gcode")]
    est = results.summary(raw, p.density, p.price)
    assert est["print_time_s"] == 3723 and est["print_time"] == "1h 2m" and est["filament_m"] == 1.0
    assert est["filament_g"] == pytest.approx(2.41 * 1.24, abs=0.05) and est["cost"] == pytest.approx(0.06, abs=0.005)
    assert est["derived"] == ["filament_g", "cost"]


def test_a_failing_slicer_says_why(tmp_path):
    p = fake_plan(tmp_path, "fail")
    code, out = driver.execute(p, timeout=60)
    with pytest.raises(driver.SliceError, match="exit code 1.*could not fit on the bed"):
        driver.collect(p, code, out)


def test_a_slow_slicer_is_stopped_on_timeout_and_cancel(tmp_path):
    p = fake_plan(tmp_path, "slow")
    t = time.monotonic()
    with pytest.raises(driver.SliceError, match="did not finish in 1 s"):
        driver.execute(p, timeout=1, poll=0.05)
    assert time.monotonic() - t < 15
    t = time.monotonic()
    calls = []

    def cancelled():
        calls.append(1)
        return len(calls) > 3

    with pytest.raises(driver.SliceError, match="stopped"):
        driver.execute(p, timeout=60, cancelled=cancelled, poll=0.05)
    assert time.monotonic() - t < 15


def test_missing_programs_are_reported(tmp_path):
    s = finder.Slicer("prusaslicer", [str(tmp_path / "missing")], "missing", "test")
    with pytest.raises(driver.SliceError, match="could not start PrusaSlicer"):
        driver.execute(driver.Plan(s, s.command, str(tmp_path), ".gcode"), timeout=5)


def test_orca_output_and_gcode_inside_the_3mf(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    with open(os.path.join(DATA, "orcaslicer.gcode"), encoding="utf-8") as fh:
        gcode = fh.read()
    with zipfile.ZipFile(str(out / "plate.gcode.3mf"), "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", gcode)
    with open(os.path.join(DATA, "orca-result.json"), encoding="utf-8") as fh:
        (out / "result.json").write_text(fh.read(), encoding="utf-8")
    s = finder.Slicer("orcaslicer", ["orca"], "orca", "test")
    p = driver.Plan(s, [], str(tmp_path), ".gcode", gcode_3mf=True)
    files, raw = driver.collect(p, 0, "")
    assert [os.path.basename(f) for f in files] == ["plate_1.gcode", "plate.gcode.3mf"]
    assert raw["time"] == 2060 and raw["filament_g"] == 10.05
    (out / "result.json").write_text(json.dumps({"return_code": -5, "error_string": "Nothing to be sliced"}),
                                     encoding="utf-8")
    for f in files:
        os.remove(f)
    with pytest.raises(driver.SliceError, match="Nothing to be sliced"):
        driver.collect(p, 0, "")


# ----------------------------------------------------------------------
# output parsers
# ----------------------------------------------------------------------

@pytest.mark.parametrize("text, secs", [("13m 53s", 833), ("29s", 29), ("1d 2h 3m 4s", 93784), ("1h 0m", 3600),
                                        ("01:02:03", 3723), ("2643", 2643), ("", None), ("soon", None)])
def test_durations(text, secs):
    assert results.parse_duration(text) == secs


def test_prusaslicer_gcode():
    raw = results.read_gcode_summary(os.path.join(DATA, "prusaslicer-2.7.2.gcode"))
    assert raw["slicer"] == "PrusaSlicer" and raw["slicer_version"] == "2.7.2"
    assert raw["filament_mm"] == 1494.16 and raw["filament_cm3"] == 3.59 and raw["time"] == 833
    est = results.summary(raw, 1.24, 20.0)  # its profile had no density and no cost
    assert est["filament_g"] == pytest.approx(4.45, abs=0.06) and est["cost"] == pytest.approx(0.09, abs=0.005)
    assert "filament_cost" not in raw  # the configuration dump is not read as results


def test_prusaslicer_binary_gcode():
    path = os.path.join(DATA, "prusaslicer-2.7.2-mk4.bgcode")
    with open(path, "rb") as fh:
        meta = results.read_bgcode_metadata(fh.read())
    assert meta["Producer"] == "PrusaSlicer 2.7.2" and meta["filament used [g]"] == "3.92"
    raw = results.read_gcode_summary(path)
    assert raw["time"] == 1177 and raw["filament_mm"] == 1283.25 and raw["cost"] == 0.14
    with open(path, "rb") as fh:
        config = results.read_bgcode_metadata(fh.read(), slicer_config=True)
    assert config["printer_model"] == "MK4"  # the deflate-compressed slicer metadata block
    with pytest.raises(ValueError):
        results.read_bgcode_metadata(b"; text gcode")


def test_orcaslicer_gcode_and_result_json():
    raw = results.read_gcode_summary(os.path.join(DATA, "orcaslicer.gcode"))
    assert raw["slicer"] == "OrcaSlicer" and raw["slicer_version"] == "2.1.1"
    assert raw["time"] == 2060 and raw["model_time"] == 1875 and raw["layers"] == 100
    assert raw["filament_mm"] == 3367.94 and raw["filament_g_total"] == 10.05 and raw["cost_total"] == 0.2
    with open(os.path.join(DATA, "orca-result.json"), encoding="utf-8") as fh:
        res = results.parse_orca_result(fh.read())
    assert res == {"time": 2060.0, "filament_g": 10.05, "filament_mm": 3370.0}
    assert results.parse_orca_result('{"return_code": -1, "error_string": "bad"}') == {"error": "bad"}
    assert results.parse_orca_result("not json") == {}


def test_curaengine_log_and_placeholders():
    raw = results.read_gcode_summary(os.path.join(DATA, "curaengine.gcode"))
    assert "time" not in raw and "filament_mm" not in raw  # ;TIME:6666 and 0m are placeholders
    with open(os.path.join(DATA, "curaengine.log"), encoding="utf-8") as fh:
        log = results.parse_cura_log(fh.read())
    assert log == {"slicer": "CuraEngine", "time": 2643.0, "filament_cm3": 6.127}
    est = results.summary(log, 1.24, 20)
    assert est["filament_m"] == pytest.approx(2.55, abs=0.01) and est["filament_g"] == pytest.approx(7.6, abs=0.05)
    assert results.parse_comments(";TIME:1234\n;Filament used: 1.5m, 0.5m\n;LAYER_COUNT:50") == {
        "time": 1234.0, "filament_mm": 2000.0, "layers": 50.0}


def test_multi_extruder_values_are_summed():
    raw = results.parse_comments("; filament used [mm] = 1000.5, 200.5\n; filament used [g] = 3.00, 1.00")
    assert raw == {"filament_mm": 1201.0, "filament_g": 4.0}


# ----------------------------------------------------------------------
# the rough estimate
# ----------------------------------------------------------------------

def test_rough_estimate_of_a_cube():
    # a 20 mm cube: 8000 mm³, 2400 mm²; PrusaSlicer 2.7 with the MK4 profile: 3.09 cm³ in 19m 37s
    est = results.rough_estimate(8000, 2400, 20, density=1.24, price_per_kg=20)
    assert 2.5 < est["filament_cm3"] < 3.7 and 10 * 60 < est["print_time_s"] < 30 * 60
    assert est["breakdown_cm3"]["shell"] == pytest.approx(2.16) and est["layers"] == 100
    assert est["filament_g"] == pytest.approx(est["filament_cm3"] * 1.24, abs=0.1)
    solid = results.rough_estimate(8000, 2400, 20, infill=100)
    assert solid["filament_cm3"] == pytest.approx(8.0)
    tiny = results.rough_estimate(10, 1000, 1)  # all shell: capped at the volume
    assert tiny["filament_cm3"] == pytest.approx(0.01)
    copies = results.rough_estimate(8000, 2400, 20, copies=4, support_volume=1000)
    assert copies["filament_cm3"] == pytest.approx(4 * (est["filament_cm3"] + 0.15), abs=0.02)


def test_rough_estimate_follows_layer_height_and_nozzle():
    # the same plastic through half the layer height takes about twice as long; thick layers are capped by
    # what a hot end melts
    assert results.flow_rates() == (results.SHELL_FLOW, results.INFILL_FLOW, results.SUPPORT_FLOW)
    assert results.flow_rates(0.1) == pytest.approx((2.0, 4.5, 3.5))
    assert results.flow_rates(0.3, 0.6) == pytest.approx((9.0, results.MAX_FLOW, results.MAX_FLOW))
    std = results.rough_estimate(48000, 8800, 20)
    fine = results.rough_estimate(48000, 8800, 20, layer_height=0.1)
    draft = results.rough_estimate(48000, 8800, 20, layer_height=0.28)
    assert fine["filament_cm3"] == std["filament_cm3"] == draft["filament_cm3"]
    assert 1.8 < fine["print_time_s"] / std["print_time_s"] < 2.1
    assert 0.65 < draft["print_time_s"] / std["print_time_s"] < 0.8
    more_walls = results.rough_estimate(48000, 8800, 20, perimeters=4)
    assert more_walls["filament_cm3"] > std["filament_cm3"] and more_walls["print_time_s"] > std["print_time_s"]


# ----------------------------------------------------------------------
# 3MF
# ----------------------------------------------------------------------

def test_3mf_objects_parts_colours_and_copies(tmp_path):
    path = str(tmp_path / "plate.3mf")
    asm = threemf.Object3MF("Gripper", [cube("Base", color=(1, 0, 0), material="PLA"),
                                        cube("Jaw", 30, color=(0, 0, 1), material="PETG")])
    single = threemf.Object3MF("Knob", [cube("Knob", color=(0.5, 0.5, 0.5))], threemf.grid(2, (20, 20), (100, 100)))
    threemf.write_3mf(path, [asm, single], title="Demo & <test>")
    got = threemf.read_3mf_objects(path)
    assert [(g["name"], g["parts"], g["triangles"], g["unit"]) for g in got] == [
        ("Gripper", ["Base", "Jaw"], 24, "millimeter"), ("Knob", ["Knob"], 12, "millimeter"),
        ("Knob", ["Knob"], 12, "millimeter")]
    assert got[1]["transform"] == "1 0 0 0 1 0 0 0 1 87.5 100 0" and got[2]["transform"] == "1 0 0 0 1 0 0 0 1 112.5 100 0"
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        model = zf.read("3D/3dmodel.model").decode("utf-8")
        config = zf.read("Metadata/model_settings.config").decode("utf-8")
    assert "[Content_Types].xml" in names and "_rels/.rels" in names and "Metadata/Slic3r_PE_model.config" in names
    assert '<base name="PLA" displaycolor="#FF0000"/>' in model and '<base name="PETG" displaycolor="#0000FF"/>' in model
    assert 'pid="1" p1="1"' in model  # the second part's triangles carry its own material
    assert "Demo &amp; &lt;test&gt;" in model
    assert '<volume firstid="0" lastid="11">' in config and '<volume firstid="12" lastid="23">' in config


def test_3mf_of_single_objects_has_no_parts_config(tmp_path):
    path = str(tmp_path / "one.3mf")
    threemf.write_3mf(path, [threemf.Object3MF("Plain", [cube()])])
    with zipfile.ZipFile(path) as zf:
        assert "Metadata/Slic3r_PE_model.config" not in zf.namelist()
        assert "basematerials" not in zf.read("3D/3dmodel.model").decode("utf-8")  # no colour, no material
    with pytest.raises(ValueError):
        threemf.write_3mf(path, [])
    with pytest.raises(ValueError):
        threemf.Object3MF("empty", [])


def test_stl_for_curaengine(tmp_path):
    path = str(tmp_path / "m.stl")
    asm = threemf.Object3MF("Asm", [cube(), cube("b", 30)], threemf.grid(3, (50, 20), (0, 0)))
    knob = threemf.Object3MF("Knob", [cube()], [threemf.translation(100, 0, 0)])
    threemf.write_stl(path, [asm, knob])
    with open(path, "rb") as fh:
        data = fh.read()
    assert len(data) == 84 + 50 * 12 * 7 and int.from_bytes(data[80:84], "little") == 84
    last = struct.unpack("<12fH", data[-50:])
    assert 90 <= last[3] <= 110  # the knob is where its own build item puts it


# ----------------------------------------------------------------------
# orientation and placement (print_tools, without FreeCAD)
# ----------------------------------------------------------------------

@pytest.mark.parametrize("up", [(0, 0, 1), (0, 0, -1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0),
                                (0.6, 0, 0.8), (0, 0.6, -0.8)])
def test_rotations_turn_up_to_z(up):
    r = print_tools._rotation(up)
    turned = [sum(r[i][j] * up[j] for j in range(3)) for i in range(3)]
    assert turned == pytest.approx([0, 0, 1], abs=1e-9)
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1]) - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))
    assert det == pytest.approx(1.0)


def test_orient_and_place():
    tall = threemf.Object3MF("Post", [threemf.Mesh("Post", [(x / 2, y / 2, z * 3) for x, y, z in CUBE_POINTS], CUBE_TRIS)])
    print_tools.orient(tall, (1, 0, 0))  # lay it down: +X up
    assert print_tools.size_of(tall) == pytest.approx((60, 10, 10))
    lo, hi = print_tools.bounds(tall)
    assert lo[2] == pytest.approx(0) and (lo[0] + hi[0]) == pytest.approx(0)
    other = threemf.Object3MF("Cube", [cube()])
    print_tools.orient(other, (0, 0, 1))
    print_tools.place([tall, other], 2, (125, 105))
    assert len(tall.items) == 2 and len(other.items) == 2
    xs = sorted(m[9] for o in (tall, other) for m in o.items)
    assert (xs[0] + xs[-1]) / 2 == pytest.approx(125, abs=40)
    vol, area = print_tools._volume_area([other])
    assert vol == pytest.approx(8000) and area == pytest.approx(2400)


def test_bed_problems():
    assert print_tools._bed_problem({"A": (240, 200, 100)}, [250, 210, 220], 1, "MK4") is None
    assert print_tools._bed_problem({"A": (200, 240, 100)}, [250, 210, 220], 1, "MK4") is None  # turned on the bed
    text = print_tools._bed_problem({"A": (300, 20, 10)}, [250, 210, 220], 1, "Prusa MK4")
    assert text.startswith("A is 300 x 20 x 10 mm") and "does not fit Prusa MK4's build volume (250 x 210 x 220 mm)" in text
    assert "orientation 'auto'" in text
    assert "copies do not fit" in print_tools._bed_problem({"A": (100, 100, 10)}, [250, 210, 220], 6, "MK4")
    assert print_tools._table_volume("Bambu P1S") == ([256.0, 256.0, 256.0], "Bambu Lab P1S / P1P")
    assert print_tools._table_volume("Makerbot") == (None, "Makerbot")
