"""Projects in one file (.ofproj): export, import, what is left out, and archives that must be refused."""

import json
import os
import urllib.parse
import zipfile
from types import SimpleNamespace

import pytest

from openfillet import cli
from openfillet.web import archive
from openfillet.web.archive import ArchiveError, export_project, import_project
from openfillet.web.store import ProjectStore

from test_web import new_project, web  # noqa: F401  (the fixture)


def fcstd(path, objects=1):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Document.xml", '<Document><Objects Count="%d"></Objects></Document>' % objects)


def write(path, data="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data)


@pytest.fixture
def store(tmp_path):
    return ProjectStore(str(tmp_path / "projects"))


def make_project(store, name="Bracket"):
    p = store.create(name, "a test", profile="anthropic-x")
    d = store.project_dir(p.id)
    fcstd(store.model_path(p.id), 3)
    write(os.path.join(d, "files", "bracket.step"), "STEP")
    write(os.path.join(d, "files", "drawings", "bracket.pdf"), "%PDF")

    def meta(q):
        q.files = {"bracket.step": {"source": "upload", "added": 1.0, "imported": True},
                   "gone.stl": {"source": "upload", "added": 2.0, "imported": False}}
        q.primary_file = "bracket.step"

    store.update(p.id, meta)
    write(os.path.join(d, "conversation.json"), '{"messages": []}')
    write(os.path.join(d, "conversations.json"), '{"active": null, "archived": []}')
    write(os.path.join(d, "conversations", "abcdef0123.json"), '{"messages": []}')
    write(os.path.join(d, "images", "a" * 32 + ".png"), "PNG")
    write(os.path.join(d, "attachments", "b" * 24 + ".png"), "PNG")
    write(os.path.join(d, "branches", "conversation-1.json"), "{}")
    write(os.path.join(d, "usage.json"), "{}")
    write(os.path.join(d, "history", "versions.json"), '{"versions": []}')
    write(os.path.join(d, "history", "c" * 40 + ".FCStd"), "old model")
    # what an archive leaves out
    write(os.path.join(d, ".lock.json"), "{}")
    write(os.path.join(d, "model.20260101-120000.FCBak"), "backup")
    write(os.path.join(d, "model.damaged-20260101-120000.FCStd"), "damaged")
    write(os.path.join(d, "project.json.abc123.tmp"), "half written")
    write(os.path.join(d, "files", ".upload-123"), "half uploaded")
    write(os.path.join(d, "stray.txt"), "not part of a project")
    return store.get(p.id)


def names(path):
    with zipfile.ZipFile(path) as z:
        return sorted(z.namelist())


def test_export_holds_the_project_and_leaves_out_locks_backups_and_temporary_files(store, tmp_path):
    p = make_project(store)
    out = str(tmp_path / "out" / "bracket.ofproj")
    result = export_project(store, p.id, out)
    assert result["path"] == out and result["history"] and result["files"] == 13
    assert names(out) == sorted([
        "openfillet-project.json", "project.json", "model.FCStd", "conversation.json", "conversations.json",
        "usage.json", "conversations/abcdef0123.json", "images/" + "a" * 32 + ".png",
        "attachments/" + "b" * 24 + ".png", "branches/conversation-1.json", "files/bracket.step",
        "files/drawings/bracket.pdf", "history/versions.json", "history/" + "c" * 40 + ".FCStd"])
    with zipfile.ZipFile(out) as z:
        manifest = json.loads(z.read("openfillet-project.json"))
        assert z.getinfo("model.FCStd").compress_type == zipfile.ZIP_STORED  # already compressed
        assert z.getinfo("project.json").compress_type == zipfile.ZIP_DEFLATED
    assert manifest["app"] == "openfillet" and manifest["format"] == 1 and manifest["name"] == "Bracket"
    assert not [n for n in os.listdir(str(tmp_path / "out")) if n.endswith(".tmp")]

    small = str(tmp_path / "small.ofproj")
    assert not export_project(store, p.id, small, include_history=False)["history"]
    assert not [n for n in names(small) if n.startswith("history/")]


def test_import_makes_a_new_project_with_everything(store, tmp_path):
    p = make_project(store)
    out = str(tmp_path / "bracket.ofproj")
    export_project(store, p.id, out)
    q, notes = import_project(store, out)
    assert notes == []
    assert q.id != p.id and q.name == "Bracket (2)" and q.description == "a test"
    assert q.created == p.created and q.updated >= p.updated
    # files the archive does not have are forgotten; the primary file stays
    assert set(q.files) == {"bracket.step"} and q.primary_file == "bracket.step"
    assert store.get(q.id).name == "Bracket (2)"
    src, dst = store.project_dir(p.id), store.project_dir(q.id)
    for rel in ("model.FCStd", "conversation.json", "files/bracket.step", "files/drawings/bracket.pdf",
                "history/versions.json", "conversations/abcdef0123.json", "usage.json"):
        with open(os.path.join(src, rel), "rb") as a, open(os.path.join(dst, rel), "rb") as b:
            assert a.read() == b.read(), rel
    for rel in (".lock.json", "model.20260101-120000.FCBak", "stray.txt", "openfillet-project.json"):
        assert not os.path.exists(os.path.join(dst, rel)), rel
    assert [f["name"] for f in store.list_files(q.id)] == ["bracket.step", "drawings/bracket.pdf"]
    assert not [n for n in os.listdir(store.root) if n.startswith(".")]  # nothing left behind

    r, _ = import_project(store, out, name="Renamed")
    assert r.name == "Renamed"
    assert import_project(store, out)[0].name == "Bracket (3)"


def test_import_without_history_says_so(store, tmp_path):
    p = make_project(store)
    out = str(tmp_path / "small.ofproj")
    export_project(store, p.id, out, include_history=False)
    q, notes = import_project(store, out)
    assert not os.path.exists(os.path.join(store.project_dir(q.id), "history"))
    assert len(notes) == 1 and "no version history" in notes[0]


def hostile(path, entries, manifest=None, project=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("openfillet-project.json", json.dumps(manifest or {"app": "openfillet", "format": 1}))
        if project is not False:
            z.writestr("project.json", json.dumps(project or {"name": "Evil", "files": {"../x": {}}}))
        for name, data in entries:
            z.writestr(name, data)


def test_paths_that_leave_the_project_are_skipped(store, tmp_path):
    out = str(tmp_path / "evil.ofproj")
    entries = [("../escaped.txt", "x"), ("/abs.txt", "x"), ("files/../../escaped2.txt", "x"),
               ("files\\..\\escaped3.txt", "x"), (".lock.json", "x"), ("files/.hidden", "x"),
               ("other/thing.txt", "x"), ("files/ok.step", "STEP"), ("files/a:b.step", "x"),
               ("model.FCStd.123.tmp", "x")]
    hostile(out, entries)
    q, notes = import_project(store, out, check_model=None)
    d = store.project_dir(q.id)
    found = sorted(os.path.relpath(os.path.join(f, n), d).replace(os.sep, "/")
                   for f, _, ns in os.walk(d) for n in ns)
    assert found == ["files/ok.step", "project.json"]
    assert q.files == {}
    assert "9 entries" in notes[0]
    assert sorted(os.listdir(str(tmp_path))) == ["evil.ofproj", "projects"]


@pytest.mark.parametrize("make, status, words", [
    (lambda p: open(p, "w").write("not a zip"), 415, "not an OpenFillet project archive"),
    (lambda p: zipfile.ZipFile(p, "w").writestr("project.json", "{}"), 415, "has no openfillet-project.json"),
    (lambda p: hostile(p, [], manifest={"app": "other", "format": 1}), 415, "not an OpenFillet project"),
    (lambda p: hostile(p, [], manifest={"app": "openfillet", "format": 99, "version": "9.0"}), 400, "newer OpenFillet (9.0)"),
    (lambda p: hostile(p, [], project=False), 400, "has no project.json"),
    (lambda p: hostile(p, [("model.FCStd", "truncated")]), 400, "model in this archive cannot be used"),
])
def test_archives_that_are_refused(store, tmp_path, make, status, words):
    out = str(tmp_path / "bad.ofproj")
    make(out)
    with pytest.raises(ArchiveError) as exc:
        import_project(store, out)
    assert exc.value.status == status and words in str(exc.value)
    assert os.listdir(store.root) == []  # no project, nothing half imported


def test_unpacked_size_is_limited(store, tmp_path):
    out = str(tmp_path / "big.ofproj")
    hostile(out, [("files/big.stl", "0" * 100000)])
    with pytest.raises(ArchiveError) as exc:
        import_project(store, out, max_unpacked=50000)
    assert exc.value.status == 413
    assert os.listdir(store.root) == []


def test_archive_name():
    assert archive.archive_name(SimpleNamespace(name='Gear/box: v2?')) == "Gear box v2.ofproj"
    assert archive.archive_name(SimpleNamespace(name="...")) == "project.ofproj"


# ----------------------------------------------------------------------
# the app's API
# ----------------------------------------------------------------------

def test_export_and_import_through_the_app(web, tmp_path):  # noqa: F811
    c = web.client
    web.service.check_model = None  # the fake engine's models are JSON, not FreeCAD files
    pid = new_project(c, "My Bracket")
    c.upload(pid, "flange.step", b"STEP")
    web.store.update(pid, lambda p: setattr(p, "profile", "not-set-up-here"))

    rt = web.service._rt(pid)
    rt.turn = SimpleNamespace(done=False)  # a turn is running: the model may change meanwhile
    status, data = c.json("GET", "/api/projects/%s/archive" % pid)
    assert status == 409 and "still working" in data["error"]
    rt.turn = None

    status, headers, body = c.request("GET", "/api/projects/%s/archive" % pid)
    assert status == 200 and headers["Content-Type"] == "application/zip"
    assert 'filename="My Bracket.ofproj"' in headers["Content-Disposition"]
    path = str(tmp_path / "x.ofproj")
    with open(path, "wb") as fh:
        fh.write(body)
    assert "files/flange.step" in names(path) and "history/versions.json" in names(path)
    status, _, small = c.request("GET", "/api/projects/%s/archive?history=0" % pid)
    with open(path, "wb") as fh:
        fh.write(small)
    assert not [n for n in names(path) if n.startswith("history/")]

    status, data = c.json("POST", "/api/projects/import?name=" + urllib.parse.quote("Copy ü"), data=body,
                          headers={"Content-Type": "application/zip"})
    assert status == 201, data
    q = data["project"]
    assert q["name"] == "Copy ü" and q["id"] != pid and q["profile"] == ""
    assert any("profile" in n for n in data["notes"])
    status, p = c.json("GET", "/api/projects/" + q["id"])
    assert [f["name"] for f in p["files"]] == ["flange.step"] and p["primary_file"] == "flange.step"
    assert p["history"]  # the copied history opens

    assert c.json("POST", "/api/projects/import", data=b"not a zip")[0] == 415
    assert c.json("POST", "/api/projects/import", data=b"x" * (64 * 1024 + 1))[0] == 413
    assert c.json("POST", "/api/projects/import", data=body, csrf=False)[0] == 403
    assert not [n for n in os.listdir(web.store.root) if n.startswith(".")]


# ----------------------------------------------------------------------
# the command line
# ----------------------------------------------------------------------

def test_cli_project_list_export_import(store, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("OPENFILLET_DATA", raising=False)
    p = make_project(store, "Pump housing")
    data = ["--data", store.root]
    assert cli.main(["project", "list"] + data) == 0
    assert "Pump housing" in capsys.readouterr().out
    folder = str(tmp_path / "exports")
    os.makedirs(folder)
    assert cli.main(["project", "export", "pump HOUSING", folder, "--no-history"] + data) == 0
    out = os.path.join(folder, "Pump housing.ofproj")
    assert "without version history" in capsys.readouterr().out and os.path.isfile(out)
    assert cli.main(["project", "export", p.id[:6], str(tmp_path / "named")] + data) == 0
    assert os.path.isfile(str(tmp_path / "named.ofproj"))
    with pytest.raises(SystemExit) as exc:
        cli.main(["project", "export", "nothing"] + data)
    assert "no project 'nothing'" in str(exc.value)

    assert cli.main(["project", "import", out, "--name", "Pump v2"] + data) == 0
    printed = capsys.readouterr().out
    assert "Imported Pump v2" in printed and "no version history" in printed
    assert sorted(q.name for q in store.list()) == ["Pump housing", "Pump v2"]
    assert cli.main(["project", "import", str(tmp_path / "missing.ofproj")] + data) == 1
    assert "No such file" in capsys.readouterr().err
