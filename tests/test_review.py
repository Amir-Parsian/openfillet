"""Design reviews without FreeCAD: storing and merging comments, the files, and the web app's routes
(openfillet/web/review*.py)."""

import base64
import hashlib
import json
import os
import re
import zipfile

import pytest

from openfillet.llm.types import ToolCall
from openfillet.web import review_package as packages
from openfillet.web.archive import export_project, import_project
from openfillet.web.review_compare import compare
from openfillet.web.review_store import ReviewStore, clean_entries, clean_entry, new_id
from openfillet.web.store import StoreError

from review_model import snapshot, snapshot_file
from test_web import new_project, web  # noqa: F401 - the fixture

V = {"id": 2, "hash": "a" * 40}


def comment(text="Too thin", author="Ada", **more):
    return dict({"kind": "comment", "text": text, "author": author, "version": V, "anchor": {}}, **more)


# ----------------------------------------------------------------------
# entries and merging
# ----------------------------------------------------------------------

def test_entries_are_stored_and_deleted_with_what_answers_them(tmp_path):
    store = ReviewStore(str(tmp_path / "review"))
    anchor = {"object": "Plate", "label": "Plate", "element": "Face3", "point": [1, 2, 3], "mark": [4, 1, 2, 3]}
    first = store.add(comment(anchor=anchor, id="ignored", time=1))
    assert first["anchor"] == anchor and first["id"] != "ignored" and first["time"] > 1e9
    reply = store.add({"kind": "reply", "thread": first["id"], "text": "Yes", "author": "Grace"})
    store.add({"kind": "state", "thread": first["id"], "resolved": True, "seen": [reply["id"]], "author": "Ada"})
    approval = store.add({"kind": "approval", "version": V, "author": "Grace"})
    assert len(ReviewStore(str(tmp_path / "review")).entries()) == 4
    assert len(store.delete(first["id"])) == 3
    assert [e["id"] for e in store.entries()] == [approval["id"]]
    with pytest.raises(StoreError):
        store.delete(first["id"])
    for bad in (comment(text="  "), comment(author=" "), dict(comment(), kind="other"),
                {"kind": "reply", "thread": new_id(), "text": "to nothing", "author": "Ada"}):
        with pytest.raises(StoreError):
            store.add(bad)


def test_merging_loses_nothing_in_any_order(tmp_path):
    a, b = ReviewStore(str(tmp_path / "a")), ReviewStore(str(tmp_path / "b"))
    shared = a.add(comment())
    b.merge([shared])
    a.add({"kind": "reply", "thread": shared["id"], "text": "from a", "author": "Ada"})
    b.add({"kind": "reply", "thread": shared["id"], "text": "from b", "author": "Grace"})
    b.add({"kind": "state", "thread": shared["id"], "resolved": True, "seen": [], "author": "Grace"})
    from_a, from_b = a.entries(), b.entries()
    assert len(a.merge(from_b)["added"]) == 2 and len(b.merge(from_a)["added"]) == 1
    assert a.entries() == b.entries() and len(a.entries()) == 4
    again = a.merge(from_b)
    assert again == {"added": [], "known": 3, "deleted": 0}


def test_an_entry_that_takes_anothers_id_does_not_replace_it(tmp_path):
    store = ReviewStore(str(tmp_path / "r"))
    mine = store.add(comment("the original"))
    forged = clean_entry(dict(mine, text="something else"))
    assert len(store.merge([forged])["added"]) == 1
    assert store.merge([forged])["known"] == 1
    assert sorted(e["text"] for e in store.entries()) == ["something else", "the original"]
    assert [e["text"] for e in store.entries() if e["id"] == mine["id"]] == ["the original"]


def test_what_was_deleted_here_stays_deleted(tmp_path):
    store = ReviewStore(str(tmp_path / "r"))
    gone = store.add(comment())
    store.delete(gone["id"])
    assert store.merge([gone]) == {"added": [], "known": 0, "deleted": 1}
    reply = clean_entry({"kind": "reply", "id": new_id(), "time": 5, "thread": gone["id"], "text": "late", "author": "G"})
    assert len(store.merge([reply])["added"]) == 1  # a reply nobody has seen yet is kept


def test_entries_from_outside_are_rebuilt():
    good = dict(comment(), id=new_id(), time=5)
    out = clean_entry(dict(good, extra="x", text="a\u202eb\x00c", author="Eve\nApproved by Ada", anchor={
        "object": "P", "element": "../../etc", "point": [1, 2, "3"], "mark": [1e999, 0, 0, 0], "html": "<b>"}))
    assert "extra" not in out and "html" not in out["anchor"]
    assert "element" not in out["anchor"] and "point" not in out["anchor"] and "mark" not in out["anchor"]
    assert "\n" not in out["author"] and "\x00" not in out["text"] and "\u202e" not in out["text"]
    for bad in (None, [], "x", {}, dict(good, id="../../x"), dict(good, kind=["comment"]), dict(good, version={"id": 1}),
                dict(good, text=5), dict(good, version={"id": True, "hash": "a" * 40})):
        assert clean_entry(bad) is None, bad
    assert clean_entries({"not": "a list"}) == []


def test_damaged_files_in_the_folder_are_skipped(tmp_path):
    store = ReviewStore(str(tmp_path / "r"))
    kept = store.add(comment())
    folder = tmp_path / "r" / "entries"
    (folder / (new_id() + ".json")).write_text("{")
    (folder / (new_id() + ".json")).write_text(json.dumps(kept))  # another entry's content under this name
    (folder / "notes.txt").write_text("x")
    assert store.entries() == [kept]


# ----------------------------------------------------------------------
# comparing
# ----------------------------------------------------------------------

def test_compare_tells_what_changed():
    result = compare(snapshot(["plate:0:20", "pin:50:5", "rib:80:5"]), snapshot(["plate:0:30", "pin:60:5", "cap:90:5"]))
    parts = {p["name"]: p for p in result["parts"]}
    assert {n: p["status"] for n, p in parts.items()} == {
        "plate": "changed", "pin": "moved", "rib": "removed", "cap": "added"}
    assert parts["plate"]["after_faces"] == [1, 2, 3, 4, 5]  # the end at x = 0 stayed
    assert [r for p in result["parameters"] if p["name"] == "plate" for r in p["rows"]] == [["Length", "20 mm", "30 mm"]]
    assert [row for row in result["totals"] if row[0] == "Mass"][0][1:] == ["23.55 g", "31.4 g (+33.3 %)"]


# ----------------------------------------------------------------------
# the files
# ----------------------------------------------------------------------

def package(entries=(), title="Bracket", message="", before=None):
    after = snapshot(["plate:0:30"])
    args = [dict(V, id=1, hash="b" * 40, time=1.0), before, compare(before, after)] if before else []
    return packages.package_data(new_id(), new_id(), title, message, "Ada", dict(V, time=2.0), after, list(entries), *args)


def damaged(change):
    data = package(before=snapshot(["plate:0:20"]))
    change(data)
    return packages.write_package(data)


def test_a_package_reads_back_and_its_page_is_sealed():
    evil = "</script><script>alert(1)</script><!-- & \u2028"
    entry = clean_entry(dict(comment(evil, evil), id=new_id(), time=5))
    data = package([entry], title=evil, message=evil, before=snapshot(["plate:0:20"]))
    raw = packages.write_package(data)
    kind, read = packages.read(raw)
    assert kind == "package" and read["entries"] == [entry] and read["unreadable"] == 0
    assert read["version"]["scene"] == data["version"]["scene"] and read["comparison"] == data["comparison"]

    page = raw.decode("utf-8")
    assert page.count("<script") == page.count("</script>") == len(packages.SCRIPTS) + 1
    assert "<script>alert" not in page
    policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1)
    assert policy.startswith("default-src 'none'") and "unsafe" not in policy and "http" not in policy
    hashes = set(re.findall(r"'(sha256-[^']+)'", policy))
    inline = re.findall(r"<(?:script|style)>(.*?)</(?:script|style)>", page, flags=re.S)
    assert {"sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() for s in inline} == hashes
    assert len(inline) == len(packages.SCRIPTS) + 1


def test_a_package_does_not_hold_what_the_user_asked_for():
    data = packages.package_data(new_id(), new_id(), "T", "", "", dict(V, time=1, label="my secret request", source="turn"),
                                 snapshot(["plate"]), [])
    assert b"secret" not in packages.write_package(data)


def test_damaged_and_forged_files_are_refused():
    def points_outside(data):
        from openfillet.scene.model import b64
        from array import array
        data["version"]["scene"]["objects"][0]["indices"] = b64(array("I", [0, 1, 999] * 12))

    def twice(data):
        data["version"]["scene"]["objects"] *= 2

    changes = [points_outside, twice, lambda d: d.update(design="../x"), lambda d: d.update(id=None),
               lambda d: d["version"].update(hash="zz"), lambda d: d["version"].update(scene=None),
               lambda d: d["version"]["scene"]["objects"][0].update(positions="AAA"),
               lambda d: d["version"]["scene"]["objects"][0].update(positions=b"\0\0\xc0\x7f".hex()),
               lambda d: d["version"]["scene"]["objects"][0].update(face_verts=""),
               lambda d: d.update(comparison=[]), lambda d: d.update(format=99), lambda d: d.update(app="x")]
    for i, change in enumerate(changes):
        with pytest.raises(packages.ReviewFileError):
            packages.read(damaged(change))
            pytest.fail("change %d was taken" % i)
    for raw in (b"", b"{", b"[]", b"null", b"<html></html>", b"PK\x03\x04", b"\xff\xfe", b"{" * 100000,
                b'{"app": "openfillet-review"}', packages._OPEN + b"[" * 100000 + packages._CLOSE):
        with pytest.raises(packages.ReviewFileError):
            packages.read(raw)


def test_a_reply_holds_only_what_is_new():
    old = clean_entry(dict(comment("old"), id=new_id(), time=1))
    new = clean_entry(dict(comment("new", "Grace"), id=new_id(), time=2))
    sent = package([old])
    data = packages.reply_data(sent, [old, new])
    kind, read = packages.read(json.dumps(data).encode())
    assert kind == "reply" and read["entries"] == [new]
    assert read["design"] == sent["design"] and read["package"] == sent["id"]
    data["entries"].append({"kind": "comment", "text": "no id"})
    assert packages.read(json.dumps(data).encode())[1]["unreadable"] == 1


# ----------------------------------------------------------------------
# the web app
# ----------------------------------------------------------------------

@pytest.fixture
def reviewed(web):  # noqa: F811
    """(web, project id, older version, current version) of a model whose plate grew."""
    web.backend.snapshot = snapshot_file
    c = web.client
    pid = new_project(c)
    for name in ("pin:50:5", "plate:0:30"):
        web.provider.script = [[ToolCall("t", "add_object", {"name": name})], "Done."]
        c.chat(pid, "please add the secret " + name.split(":")[0])
    versions = c.json("GET", "/api/projects/%s/review" % pid)[1]["versions"]
    return web, pid, versions[1]["id"], versions[0]["id"]


def post_file(c, path, raw):
    return c.json("POST", path, data=raw, headers={"Content-Type": "application/octet-stream"})


def test_the_whole_way_of_a_review(reviewed):
    web, pid, older, current = reviewed  # noqa: F811
    c, base = web.client, "/api/projects/%s/review" % pid
    status, mine = c.json("POST", base + "/entries", comment("Thick enough?", version={"id": current, "hash": "0" * 40}))
    assert status == 201 and mine["version"]["hash"] != "0" * 40  # the server knows which model it was
    assert c.json("POST", base + "/entries", comment(version={"id": 99}))[0] == 404
    status, _, seen = c.gzip_json(base + "/versions/%d" % current)
    assert status == 200, seen
    assert [o["name"] for o in seen["scene"]["objects"]] == ["pin", "plate"]
    assert [p["status"] for p in c.gzip_json(base + "/compare/%d/%d" % (older, current))[2]["parts"]] == ["added"]

    # the file, and what the user is told is in it
    status, made = c.json("POST", base + "/package", {"version": current, "baseline": older, "sender": "Ada",
                                                      "message": "Have a look", "comments": True})
    assert status == 201, made
    says = made["contents"]
    assert says["parts"] == ["Pin", "Plate"] and says["people"] == ["Ada"] and says["sender"] == "Ada"
    assert [e["text"] for e in says["entries"]] == ["Thick enough?"]
    status, headers, raw = c.request("GET", base + "/package/" + made["token"])
    assert status == 200 and len(raw) == says["bytes"]
    assert headers["Content-Disposition"].startswith("attachment") and "html" not in headers["Content-Type"]
    assert b"secret" not in raw
    assert c.json("GET", "/api/projects/%s/review/package/%s" % (new_project(c, "Other"), made["token"]))[0] == 404
    without = c.json("POST", base + "/package", {"version": current})[1]["contents"]
    assert without["entries"] == [] and without["people"] == [] and without["sender"] == ""

    # the reviewer opens it in OpenFillet
    status, opened = post_file(c, "/api/reviews", raw)
    assert status == 201
    rid = opened["review"]
    assert post_file(c, "/api/reviews", raw)[1]["review"] == rid
    there = "/api/reviews/%s" % rid
    assert c.json("GET", there + "/reply")[0] == 409  # nothing to send back yet
    assert c.json("POST", there + "/entries", {"kind": "reply", "thread": mine["id"], "text": "Yes", "author": "Grace"})[0] == 201
    assert c.json("POST", there + "/entries", {"kind": "approval", "version": {"id": current}, "author": "Grace"})[0] == 201
    assert c.json("POST", there + "/entries", comment(version={"id": 77}))[0] == 400
    review = c.gzip_json(there)[2]
    assert review["sent"] == [mine["id"]] and len(review["entries"]) == 3
    assert [r["sender"] for r in c.json("GET", "/api/reviews")[1]["reviews"]] == ["Ada"]
    status, headers, answer = c.request("GET", there + "/reply")
    assert status == 200 and "Grace" in headers["Content-Disposition"]

    # and back: dropped on the app it finds its project, and adding it twice changes nothing
    c.json("POST", base + "/entries", {"kind": "reply", "thread": mine["id"], "text": "Meanwhile", "author": "Ada"})
    status, got = post_file(c, "/api/reviews", answer)
    assert (status, got["project"], got["merged"]["added"], got["merged"]["people"]) == (201, pid, 2, ["Grace"])
    assert post_file(c, base + "/file", answer)[1]["added"] == 0
    assert len(c.json("GET", base)[1]["entries"]) == 4
    listing = c.json("GET", "/api/projects/%s/history" % pid)[1]["versions"]
    assert [v.get("approved") for v in listing] == [["Grace"], None, None]
    other = new_project(c, "Another")
    assert post_file(c, "/api/projects/%s/review/file" % other, answer)[0] == 409
    assert c.json("DELETE", there) == (200, {"deleted": rid}) and c.json("GET", there)[0] == 404


def test_the_routes_need_the_apps_own_page_and_take_no_other_files(reviewed):
    web, pid, _older, current = reviewed  # noqa: F811
    c, base = web.client, "/api/projects/%s/review" % pid
    assert c.json("POST", base + "/entries", comment(version={"id": current}), csrf=False)[0] == 403
    assert c.json("POST", "/api/reviews", data=b"{}", csrf=False)[0] == 403
    assert post_file(c, "/api/reviews", b"<html>hello</html>")[0] == 415
    assert post_file(c, base + "/file", b"\x00\x01")[0] == 415
    assert c.json("GET", base + "/versions/99")[0] == 404
    assert c.json("DELETE", base + "/entries/" + new_id())[0] == 404


def test_comments_travel_with_an_exported_project(reviewed, tmp_path):
    web, pid, _older, current = reviewed  # noqa: F811
    c = web.client
    c.json("POST", "/api/projects/%s/review/entries" % pid, comment(version={"id": current}))
    made = c.json("POST", "/api/projects/%s/review/package" % pid, {"version": current})[1]
    raw = c.request("GET", "/api/projects/%s/review/package/%s" % (pid, made["token"]))[2]
    with zipfile.ZipFile(web.store.model_path(pid), "w") as z:  # an archive's model has to be a FreeCAD file
        z.writestr("Document.xml", '<Document><Objects Count="1"></Objects></Document>')
    out = str(tmp_path / "bracket.ofproj")
    export_project(web.store, pid, out)
    assert any(n.startswith("review/entries/") for n in zipfile.ZipFile(out).namelist())
    copy_id = import_project(web.store, out)[0].id
    assert [e["text"] for e in web.service.review._entries(copy_id).entries()] == ["Too thin"]
    # both are the same design now: the app does not guess which one a reply is for
    sent = packages.read(raw)[1]
    reply = packages.reply_data(sent, [clean_entry(dict(comment("hi"), id=new_id(), time=3))])
    status, said = post_file(c, "/api/reviews", json.dumps(reply).encode())
    assert status == 409 and "More than one project" in said["error"]
    assert post_file(c, "/api/projects/%s/review/file" % copy_id, json.dumps(reply).encode())[1]["added"] == 1


def test_an_approved_version_is_not_pruned(reviewed):
    web, pid, older, current = reviewed  # noqa: F811
    c = web.client
    approval = c.json("POST", "/api/projects/%s/review/entries" % pid,
                      {"kind": "approval", "version": {"id": older}, "author": "Ada"})[1]
    hist = web.service._hist(web.service._rt(pid))

    def left():  # one more version in a history that keeps two
        hist._prune({"max_versions": 2})
        return [v["id"] for v in hist._load()["versions"]]

    assert left() == [older, current]
    c.json("POST", "/api/projects/%s/review/entries" % pid, {"kind": "withdrawal", "target": approval["id"], "author": "Ada"})
    web.provider.script = [[ToolCall("t", "add_object", {"name": "cap"})], "Done."]
    c.chat(pid, "add a cap")
    assert left() == [current, current + 1]


def test_the_pages_script_files_can_be_put_in_a_page():
    for name in packages.SCRIPTS:
        text = packages._static(name)
        assert "</script" not in text.lower() and "<!--" not in text, name
    for name in packages.STYLES:
        text = packages._static(name)
        assert "</style" not in text.lower() and "url(" not in text and "@import" not in text, name
    assert os.path.isfile(os.path.join(packages.STATIC_DIR, "review.js"))
