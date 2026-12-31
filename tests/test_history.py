"""Version history (undo, redo, restore) and archived conversations in the web app, with the fake CAD
backend of test_web (a model is a JSON list of object names)."""

import io
import json
import os
import time
import zipfile

import pytest

from openfillet.llm.types import ToolCall
from openfillet.scene.png import encode_png
from openfillet.web.conversations import ConversationArchive
from openfillet.web.history import ModelHistory, fingerprint
from openfillet.web.service import HISTORY_PREFIX

from test_web import blocking, command_registry, new_project, web  # noqa: F401 - the fixture

PNG = encode_png(1, 1, b"\xff\x00\x00")


def model(w, pid):
    with open(w.store.model_path(pid)) as fh:
        return json.load(fh)


def history(c, pid):
    status, data = c.json("GET", "/api/projects/%s/history" % pid)
    assert status == 200, data
    return data


def add(w, pid, name, text=None):
    """One copilot turn that adds an object."""
    w.provider.script = [[ToolCall("t-" + name, "add_object", {"name": name})], "Added %s." % name]
    return w.client.chat(pid, text or "add a " + name)


# ----------------------------------------------------------------------
# undo and redo
# ----------------------------------------------------------------------

def test_versions_undo_redo_and_redo_branch(web):
    c = web.client
    pid = new_project(c)
    web.backend.thumbnail = lambda ctx: PNG
    add(web, pid, "rib")
    add(web, pid, "boss")
    web.provider.script = ["Nothing to change."]
    c.chat(pid, "just looking")  # a turn that changes nothing makes no version
    h = history(c, pid)
    assert [(v["id"], v["source"], v["label"]) for v in h["versions"]] == [
        (3, "turn", "add a boss"), (2, "turn", "add a rib"), (1, "initial", "New project")]
    assert h["current"] == 3 and h["can_undo"] and not h["can_redo"] and h["undo_label"] == "add a boss"
    assert all(v["thumbnail"] for v in h["versions"]) and "hash" not in h["versions"][0]
    assert h["versions"][1]["turn"] == 0 and h["versions"][0]["turn"] == 1 and h["versions"][0]["conversation"]

    # undo twice, step by step, then redo once
    status, res = c.json("POST", "/api/projects/%s/undo" % pid)
    assert status == 200 and res["undone"] == 1 and res["version"]["id"] == 2 and res["from"]["id"] == 3
    assert model(web, pid) == ["tool:rib"] and res["history"]["can_redo"] and res["history"]["redo_label"] == "add a boss"
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["version"]["id"] == 1
    assert model(web, pid) == []
    res = c.json("POST", "/api/projects/%s/undo" % pid)[1]
    assert res["undone"] == 0 and not res["history"]["can_undo"] and model(web, pid) == []
    status, res = c.json("POST", "/api/projects/%s/redo" % pid)
    assert res["redone"] == 1 and res["version"]["id"] == 2 and model(web, pid) == ["tool:rib"]
    h = history(c, pid)
    assert h["current"] == 2 and h["can_redo"] and [v["undone"] for v in h["versions"]] == [True, False, False]

    # the model the copilot works on is the undone one, and it hears what happened (once)
    web.provider.requests.clear()
    add(web, pid, "web")
    context = web.provider.requests[0][-1].content[0].text
    assert HISTORY_PREFIX in context and 'the user undid "add a boss" (version 3)' in context
    assert 'the user redid "add a rib"' in context
    assert model(web, pid) == ["tool:rib", "tool:web"]
    web.provider.script = ["ok"]
    web.provider.requests.clear()
    c.chat(pid, "and now?")
    assert HISTORY_PREFIX not in web.provider.requests[0][-1].content[0].text

    # the new change discarded the redo step; the undone version stays in the list (restorable)
    h = history(c, pid)
    assert not h["can_redo"] and [v["id"] for v in h["versions"]] == [4, 3, 2, 1]
    assert {v["id"]: v["on_line"] for v in h["versions"]} == {4: True, 3: False, 2: True, 1: True}
    assert h["versions"][0]["parent"] == 2
    assert c.json("POST", "/api/projects/%s/redo" % pid)[1]["redone"] == 0

    # the project says what Undo and Redo would do, for the page's buttons
    p = c.json("GET", "/api/projects/" + pid)[1]
    assert p["history"]["can_undo"] and p["history"]["undo_label"] == "add a web"

    # a restarted server continues the history
    service = web.new_service()
    web.httpd.app.service = service
    assert history(c, pid)["current"] == 4
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["version"]["id"] == 2
    assert model(web, pid) == ["tool:rib"]


def test_restore_download_and_thumbnails(web):
    c = web.client
    pid = new_project(c)
    web.backend.thumbnail = lambda ctx: PNG
    add(web, pid, "rib")
    add(web, pid, "boss")
    status, res = c.json("POST", "/api/projects/%s/history/2/restore" % pid)
    assert status == 200 and res["restored"] is True
    v = res["version"]
    assert v["id"] == 4 and v["source"] == "restore" and v["restored_from"] == 2 and v["parent"] == 3
    assert v["label"] == "Restored version 2: add a rib" and model(web, pid) == ["tool:rib"]
    # restoring the model it already is changes nothing
    assert c.json("POST", "/api/projects/%s/history/2/restore" % pid)[1]["restored"] is False
    # the restore is a version of its own: Undo goes back to before it
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["version"]["id"] == 3
    assert model(web, pid) == ["tool:rib", "tool:boss"]

    # download a version's file and its thumbnail
    status, headers, body = c.request("GET", "/api/projects/%s/history/2/model" % pid)
    assert status == 200 and json.loads(body) == ["tool:rib"]
    assert "Bracket-v2.FCStd" in headers["Content-Disposition"]
    status, headers, body = c.request("GET", "/api/projects/%s/history/2/thumbnail" % pid)
    assert status == 200 and headers["Content-Type"] == "image/png" and body == PNG
    for path in ("/history/99/restore", "/history/99/model", "/history/99/thumbnail"):
        method = "POST" if path.endswith("restore") else "GET"
        assert c.json(method, "/api/projects/%s%s" % (pid, path))[0] == 404
    assert c.json("POST", "/api/projects/%s/history/x/restore" % pid)[0] == 404
    assert c.json("POST", "/api/projects/%s/history/2/restore" % pid, csrf=False)[0] == 403

    # identical models share one file in the history folder
    folder = os.path.join(web.store.project_dir(pid), "history")
    assert len([n for n in os.listdir(folder) if n.endswith(".FCStd")]) == 3

    # the copilot hears of the restore
    web.provider.script = ["ok"]
    web.provider.requests.clear()
    c.chat(pid, "what happened?")
    context = web.provider.requests[0][-1].content[0].text
    assert 'the user restored version 2 ("add a rib")' in context


def test_toolbar_commands_and_imports_are_versions(web):
    c = web.client
    pid = new_project(c)
    web.service.registry_factory = command_registry
    c.upload(pid, "block.step", b"STEP")
    url = "/api/projects/%s/command" % pid
    c.json("POST", url, {"tool": "fillet", "args": {"object": "block.step", "radius": 1}})
    c.json("POST", url, {"tool": "measure", "args": {"a": "block.step"}})  # no change, no version
    c.json("POST", url, {"tool": "set_appearance", "args": {"objects": ["block.step"], "color": [1, 0, 0]}})
    h = history(c, pid)
    assert [(v["source"], v["label"]) for v in h["versions"]] == [
        ("command", 'set_appearance(objects=["block.step"], color=[1, 0, 0])'),
        ("command", "fillet(object=block.step, radius=1) -> created Fillet"),
        ("import", "Added block.step to the model"),
        ("initial", "New project")]
    for expected in (["block.step", "tool:fillet"], ["block.step"], []):
        assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["undone"] == 1
        assert model(web, pid) == expected
    # undone before the copilot heard of them: it never will
    assert web.service._runtimes[pid].commands == []


def test_unrecorded_changes_are_kept_before_undo(web):
    """A change that reached the document without a version (e.g. a crash between saving and recording)
    becomes a version before Undo moves away from it, so Redo can bring it back."""
    c = web.client
    pid = new_project(c)
    add(web, pid, "rib")
    rt = web.service._runtimes[pid]
    web.service.in_project(rt, lambda: web.backend.docs[web.backend.active]["objects"].append("stray"))
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["version"]["id"] == 2
    assert model(web, pid) == ["tool:rib"]
    assert c.json("POST", "/api/projects/%s/redo" % pid)[1]["redone"] == 1
    assert model(web, pid) == ["tool:rib", "stray"]


def rewriting(backend):
    """Make the fake backend write a document that it loaded from a file differently from one it made
    itself: the same objects, other bytes. FreeCAD does that too (see openfillet/web/history.py)."""
    open_document, save = backend.open_document, backend.save

    def opened(path, label):
        loaded = os.path.exists(path)
        name = open_document(path, label)
        backend.docs[name]["loaded"] = loaded
        return name

    def saved():
        doc = backend.docs[backend.active]
        if not doc.get("loaded"):
            return save()
        backend.record()
        with open(doc["path"], "w") as fh:
            json.dump(doc["objects"], fh, indent=1)

    backend.open_document, backend.save = opened, saved


def test_a_version_loaded_from_its_file_is_saved_differently(web):
    """What a version is saved as once it was loaded from its file is no change by the user: after Undo,
    Redo still has its step and a request that changes nothing makes no version. The same after a
    restart, which loads the model from its file as well."""
    c = web.client
    rewriting(web.backend)
    pid = new_project(c)
    add(web, pid, "rib")
    add(web, pid, "boss")

    def step(how):
        res = c.json("POST", "/api/projects/%s/%s" % (pid, how))[1]
        assert [v["label"] for v in history(c, pid)["versions"]] == ["add a boss", "add a rib", "New project"]
        return res.get("version", {}).get("id"), model(web, pid)

    assert step("undo") == (2, ["tool:rib"])
    assert step("redo") == (3, ["tool:rib", "tool:boss"])
    assert step("undo") == (2, ["tool:rib"]) and step("undo") == (1, []) and step("redo") == (2, ["tool:rib"])
    web.provider.script = ["Nothing to change."]
    c.chat(pid, "just looking")
    assert history(c, pid)["can_redo"]
    web.httpd.app.service = web.new_service()
    assert step("redo") == (3, ["tool:rib", "tool:boss"])

    # a project whose model was last saved by the document that made it, opened again
    pid = new_project(c, "Second")
    add(web, pid, "rib")
    add(web, pid, "boss")
    web.httpd.app.service = web.new_service()
    assert step("undo") == (2, ["tool:rib"]) and step("redo") == (3, ["tool:rib", "tool:boss"])
    # restoring a version makes one that shares its file
    assert c.json("POST", "/api/projects/%s/history/2/restore" % pid)[1]["version"]["id"] == 4
    folder = os.path.join(web.store.project_dir(pid), "history")
    assert len([n for n in os.listdir(folder) if n.endswith(".FCStd")]) == 3

    # a model that was changed while the server was down is still a change
    with open(web.store.model_path(pid), "w") as fh:
        json.dump(["tool:rib", "from elsewhere"], fh)
    web.httpd.app.service = web.new_service()
    res = c.json("POST", "/api/projects/%s/undo" % pid)[1]
    assert res["from"]["label"] == "Changes not yet in the history" and res["version"]["id"] == 4
    assert c.json("POST", "/api/projects/%s/redo" % pid)[1]["redone"] == 1
    assert model(web, pid) == ["tool:rib", "from elsewhere"]


def test_history_refused_while_the_copilot_works(web):
    c = web.client
    pid = new_project(c)
    add(web, pid, "rib")
    web.provider.script = [blocking]
    status, data = c.json("POST", "/api/projects/%s/chat" % pid, {"message": "long job"})
    deadline = time.time() + 5
    while len(web.provider.requests) < 3 and time.time() < deadline:
        time.sleep(0.01)
    for path in ("undo", "redo", "history/1/restore", "reset"):
        assert c.json("POST", "/api/projects/%s/%s" % (pid, path))[0] == 409, path
    assert c.json("GET", "/api/projects/%s/history" % pid)[0] == 200
    c.json("POST", "/api/projects/%s/stop" % pid)
    c.stream(pid, data["turn"])


def test_existing_projects_get_a_history(web):
    """A project from before the history: its model becomes the first version when it is opened."""
    c = web.client
    pid = new_project(c)
    with open(web.store.model_path(pid), "w") as fh:
        json.dump(["old part"], fh)
    web.store.save_conversation(pid, '{"format": 2, "meta": {}, "messages": []}')
    h = history(c, pid)
    assert [(v["source"], v["label"]) for v in h["versions"]] == [("initial", "The model when its history began")]
    assert not h["can_undo"]
    add(web, pid, "rib")
    assert c.json("POST", "/api/projects/%s/undo" % pid)[1]["undone"] == 1
    assert model(web, pid) == ["old part"]


# ----------------------------------------------------------------------
# for retry and edit of a request (gap 13): the model as it was before turn N
# ----------------------------------------------------------------------

def test_restore_before_turn(web):
    c = web.client
    pid = new_project(c)
    add(web, pid, "rib")              # turn 0: version 2
    web.provider.script = ["Fine."]
    c.chat(pid, "is it ok?")          # turn 1: no change
    add(web, pid, "boss")             # turn 2: version 3
    svc = web.service
    assert svc.version_before_turn(pid, 0)["id"] == 1
    assert svc.version_before_turn(pid, 1)["id"] == 2
    assert svc.version_before_turn(pid, 2)["id"] == 2
    assert svc.version_before_turn(pid, 9) is None
    res = svc.restore_before_turn(pid, 2)
    assert res["restored"] and res["version"]["label"] == "Restored the model from before request 3"
    assert model(web, pid) == ["tool:rib"]
    assert svc.restore_before_turn(pid, 1)["restored"] is False  # already that model
    svc.restore_before_turn(pid, 0)
    assert model(web, pid) == []
    with pytest.raises(Exception) as err:
        svc.restore_before_turn(pid, 9)
    assert getattr(err.value, "status", None) == 404


# ----------------------------------------------------------------------
# conversations
# ----------------------------------------------------------------------

def conversations(c, pid):
    status, data = c.json("GET", "/api/projects/%s/conversations" % pid)
    assert status == 200, data
    return data["conversations"]


def test_new_conversation_archives_the_old_one(web):
    c = web.client
    pid = new_project(c)
    add(web, pid, "rib", "add a rib to the bracket")
    first = conversations(c, pid)
    assert len(first) == 1 and first[0]["active"] and first[0]["title"] == "add a rib to the bracket"
    assert first[0]["turns"] == 1
    assert c.json("POST", "/api/projects/%s/reset" % pid) == (200, {"reset": True})
    assert c.json("GET", "/api/projects/" + pid)[1]["transcript"] == []
    convs = conversations(c, pid)
    assert [(x["active"], x["title"], x["turns"]) for x in convs] == [
        (True, "New conversation", 0), (False, "add a rib to the bracket", 1)]
    old = convs[1]["id"]

    # the new conversation starts afresh; the model is the project's and stays
    web.provider.script = ["Hi."]
    web.provider.requests.clear()
    c.chat(pid, "hello")
    assert len(web.provider.requests[0]) == 1 and model(web, pid) == ["tool:rib"]
    # an empty conversation is dropped, not archived
    c.json("POST", "/api/projects/%s/reset" % pid)
    c.json("POST", "/api/projects/%s/reset" % pid)
    assert len(conversations(c, pid)) == 3

    # reopen the old one: its transcript, and the model sees its history
    status, res = c.json("POST", "/api/projects/%s/conversations/%s/open" % (pid, old))
    assert status == 200 and res["conversation"]["id"] == old
    assert [e["kind"] for e in res["transcript"]] == ["user", "tool", "assistant"]
    assert [e["kind"] for e in c.json("GET", "/api/projects/" + pid)[1]["transcript"]] == ["user", "tool", "assistant"]
    web.provider.script = ["Still the bracket."]
    web.provider.requests.clear()
    c.chat(pid, "where were we?")
    assert web.provider.requests[0][1].tool_calls[0].name == "add_object"
    convs = conversations(c, pid)
    assert convs[0]["id"] == old and convs[0]["turns"] == 2 and len(convs) == 2  # the empty one was dropped

    # turn marks follow their conversation
    assert web.service.version_before_turn(pid, 0)["id"] == 1

    # rename and delete
    status, res = c.json("PATCH", "/api/projects/%s/conversations/%s" % (pid, old), {"title": "  Bracket\nrib  "})
    assert status == 200 and res["conversation"]["title"] == "Bracket rib" and res["conversation"]["renamed"]
    other = conversations(c, pid)[1]["id"]
    status, res = c.json("DELETE", "/api/projects/%s/conversations/%s" % (pid, other))
    assert status == 200 and [x["id"] for x in res["conversations"]] == [old]
    assert c.json("DELETE", "/api/projects/%s/conversations/%s" % (pid, other))[0] == 404
    assert c.json("POST", "/api/projects/%s/conversations/0000000000/open" % pid)[0] == 404
    # deleting the open conversation leaves an empty one open
    c.json("DELETE", "/api/projects/%s/conversations/%s" % (pid, old))
    assert c.json("GET", "/api/projects/" + pid)[1]["transcript"] == []
    assert web.service.version_before_turn(pid, 0, conversation=old) is None


def test_reopened_conversation_keeps_its_compaction(web):
    c = web.client
    pid = new_project(c)
    add(web, pid, "rib")
    web.provider.script = ["second answer"]
    c.chat(pid, "anything else?")
    web.provider.script = ["## Goal\nA bracket with a rib (tool:rib)."]
    status, data = c.json("POST", "/api/projects/%s/compact" % pid)
    c.stream(pid, data["turn"])
    old = conversations(c, pid)[0]["id"]
    c.json("POST", "/api/projects/%s/reset" % pid)
    c.json("POST", "/api/projects/%s/conversations/%s/open" % (pid, old))
    web.provider.script = ["ok"]
    web.provider.requests.clear()
    c.chat(pid, "next")
    first = web.provider.requests[0][0]
    assert first.content[0].text.startswith("<conversation_summary>") and "tool:rib" in first.content[0].text


def test_conversation_archive_migrates_old_projects(tmp_path):
    folder = str(tmp_path)
    saved = {"format": 2, "meta": {}, "messages": [
        {"role": "user", "content": [{"type": "text", "text": "<freecad_context>x</freecad_context>"},
                                     {"type": "text", "text": "make a very long bracket " + "x" * 80}]},
        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]}
    with open(os.path.join(folder, "conversation.json"), "w") as fh:
        json.dump(saved, fh)
    archive = ConversationArchive(folder)
    (item,) = archive.listing()
    assert item["active"] and item["turns"] == 1 and item["title"].startswith("make a very long bracket")
    assert len(item["title"]) == 60 and item["title"].endswith("…")
    assert os.path.isfile(os.path.join(folder, "conversations.json"))
    cid = item["id"]
    assert archive.start_new() == cid
    assert os.path.isfile(os.path.join(folder, "conversations", cid + ".json"))
    assert not os.path.exists(os.path.join(folder, "conversation.json"))
    # an archived file that went missing is left out
    os.remove(os.path.join(folder, "conversations", cid + ".json"))
    assert [x["active"] for x in ConversationArchive(folder).listing()] == [True]


# ----------------------------------------------------------------------
# the history store itself
# ----------------------------------------------------------------------

def fcstd(path, objects, saved="2026-01-01T00:00:00Z", touched=False, reloaded=False):
    """A model file. ``reloaded``: as FreeCAD writes the same model after loading it (another last digit)."""
    doc = ('<Document><Properties><Property name="LastModifiedDate" type="App::PropertyString" status="16777216">\n'
           '<String value="%s"/>\n</Property></Properties><Objects>%s</Objects><Q0 v="0.707106781186547%d"/></Document>'
           % (saved, "".join('<Object type="Part::Feature" name="%s"%s/>' % (o, ' Touched="1"' if touched else "")
                             for o in objects), 6 if reloaded else 5))
    if touched:
        doc = doc.replace('status="16777216"', 'status="16777217"')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Document.xml", doc)
        for o in objects:
            z.writestr(o + ".Shape.brp", "shape of " + o)
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())


def test_fingerprint_ignores_the_save_time(tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("a.FCStd", "b.FCStd", "c.FCStd"))
    fcstd(a, ["Box"])
    fcstd(b, ["Box"], saved="2026-12-11T16:42:35Z")
    fcstd(c, ["Box", "Cut"])
    assert fingerprint(a) == fingerprint(b) != fingerprint(c)
    fcstd(b, ["Box"], touched=True)  # waiting for a recompute is no change either
    assert fingerprint(a) == fingerprint(b)

    def write(path, doc, shape="shape of Box"):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("Document.xml", doc)
            z.writestr("Box.Shape.brp", shape)

    with zipfile.ZipFile(a) as z:
        doc = z.read("Document.xml")
    labelled = doc.replace(b"<Properties>", b'<Properties><Property name="Label" type="App::PropertyString">'
                                            b'<String value="Old name"/></Property>')
    write(b, labelled)
    write(c, labelled.replace(b"Old name", b"New name"))
    assert fingerprint(b) == fingerprint(c)  # the project's name is not part of the model
    # with a signature of the shapes, their BREP files (which also hold triangulations) do not count
    write(c, doc, "shape of Box, with a triangulation")
    assert fingerprint(a) != fingerprint(c)
    assert fingerprint(a, b"Box 1000 mm3") == fingerprint(c, b"Box 1000 mm3") != fingerprint(c, b"Box 999 mm3")


def test_history_dedupes_and_prunes(tmp_path):
    folder = str(tmp_path)
    model_path = os.path.join(folder, "model.FCStd")
    hist = ModelHistory(folder)
    assert hist.record("initial", "x") is None  # no model yet
    fcstd(model_path, [])
    assert hist.record("initial", "empty")["id"] == 1
    fcstd(model_path, [], saved="2027-01-01T00:00:00Z")  # saved again, unchanged
    assert hist.record("turn", "nothing") is None
    for i in range(1, 6):
        fcstd(model_path, ["Box%d" % j for j in range(i)])
        hist.record("turn", "step %d" % i, limits={"max_versions": 4})
    ids = [v["id"] for v in hist.listing()["versions"]]
    assert ids == [6, 5, 4, 3]
    files = sorted(n for n in os.listdir(hist.dir) if n.endswith(".FCStd"))
    assert len(files) == 4  # the files of pruned versions are deleted
    # Undo stops at the oldest version kept
    for _ in range(3):
        hist.moved(hist.undo_target()["id"], "undo")
    assert not hist.can_undo() and hist.current()["id"] == 3
    # by size: the current version always stays
    size = hist.current()["size"]
    fcstd(model_path, ["Other"])
    hist.record("turn", "big", limits={"max_bytes": size})
    assert [v["id"] for v in hist.listing()["versions"]] == [7]
    assert ModelHistory(folder).current()["id"] == 7  # saved on disk


def test_history_knows_a_version_as_freecad_saves_it_after_loading_it(tmp_path):
    folder = str(tmp_path)
    model_path = os.path.join(folder, "model.FCStd")
    hist = ModelHistory(folder)
    fcstd(model_path, ["Box"])
    box = hist.record("initial", "box")
    fcstd(model_path, ["Box", "Cut"])
    hist.record("turn", "cut")
    objects = {1: ["Box"], 2: ["Box", "Cut"]}

    def load(vid, how=None):
        """What the service does: the version's file becomes the model and FreeCAD opens it. The history
        looks at a copy as FreeCAD saves it now, which is also what a later save makes of the model."""
        hist.write_model(vid)
        hist.reloaded(vid, lambda path: fcstd(path, objects[vid], saved="2027-01-01T00:00:00Z", reloaded=True))
        if how:
            hist.moved(vid, how)
        return lambda: fcstd(model_path, objects[vid], saved="2027-01-02T00:00:00Z", reloaded=True)

    # without that knowledge, the file FreeCAD saves is a change
    hist.write_model(1)
    hist.moved(1, "undo")
    assert hist.holds_current()
    fcstd(model_path, ["Box"], reloaded=True)
    assert not hist.holds_current() and fingerprint(model_path) != box["hash"]
    # a FreeCAD that lost an object while loading the version does not show how the version is saved
    hist.reloaded(1, lambda path: fcstd(path, [], reloaded=True))
    fcstd(model_path, [], reloaded=True)
    assert not hist.holds_current()
    # one that loaded it all does, also if it added an object of its own
    save = load(1)
    assert hist.holds_current()  # (still the version's own file)
    save()
    assert hist.holds_current() and hist.record("command", "nothing") is None and hist.can_redo()
    assert len(os.listdir(hist.dir)) == 3  # the index and two versions: the copies are gone
    hist.reloaded(1, lambda path: fcstd(path, ["Box", "Origin"], reloaded=True))
    fcstd(model_path, ["Box", "Origin"], reloaded=True)
    assert hist.record("command", "nothing") is None
    load(2, "redo")()
    assert hist.record("command", "nothing") is None and hist.current()["id"] == 2
    fcstd(model_path, ["Box", "Cut"])  # and the file of the document that made the version still is it
    assert hist.holds_current() and hist.record("command", "nothing") is None

    # a restored version shares the file of the one it came from
    load(1)()
    restored = hist.record("restore", "back to the box", force=True)
    assert restored["id"] == 3 and restored["hash"] == box["hash"] and restored["parent"] == 2
    assert len([n for n in os.listdir(hist.dir) if n.endswith(".FCStd")]) == 2
    # a real change is a version as before, and another ModelHistory reads what this one learned
    fcstd(model_path, ["Box", "Hole"], reloaded=True)
    assert ModelHistory(folder).record("turn", "hole")["id"] == 4
    hist = ModelHistory(folder)
    load(2)()
    assert hist.record("restore", "the cut again", force=True)["id"] == 5
    load(1, "undo")()
    assert hist.record("command", "nothing") is None

    # the knowledge goes with the versions it is about
    with open(hist.index_path) as fh:
        assert len(json.load(fh)["same"]) == 3
    fcstd(model_path, ["Other"])
    hist.record("turn", "other", limits={"max_versions": 2})
    fcstd(model_path, ["Another"])
    hist.record("turn", "another", limits={"max_versions": 2})
    with open(hist.index_path) as fh:
        assert json.load(fh)["same"] == {}


def test_history_with_a_version_made_by_saving_a_loaded_one(tmp_path):
    """Histories from before this was known hold versions named "Changes not yet in the history" that are
    a loaded version saved again. Undo and Redo step through them like through any version."""
    folder = str(tmp_path)
    model_path = os.path.join(folder, "model.FCStd")
    hist = ModelHistory(folder)
    fcstd(model_path, ["Box"])
    hist.record("initial", "box")
    fcstd(model_path, ["Box"], reloaded=True)
    again = hist.record("command", "Changes not yet in the history")
    assert again["id"] == 2 and again["parent"] == 1

    def load(vid, how):
        hist.write_model(vid)
        hist.reloaded(vid, lambda path: fcstd(path, ["Box"], reloaded=True))
        hist.moved(vid, how)
        fcstd(model_path, ["Box"], saved="2027-01-02T00:00:00Z", reloaded=True)  # the next save

    load(1, "undo")  # version 1 is saved as the file of version 2 once it was loaded
    assert hist.record("command", "Changes not yet in the history") is None and hist.can_redo()
    load(2, "redo")
    assert hist.record("command", "Changes not yet in the history") is None and hist.current()["id"] == 2
    assert [v["id"] for v in hist.listing()["versions"]] == [2, 1]
    # restoring version 1 from there still makes a version, as every restore does
    hist.write_model(1)
    hist.reloaded(1, lambda path: fcstd(path, ["Box"], reloaded=True))
    assert hist.record("restore", "Restored version 1: box", force=True)["id"] == 3
