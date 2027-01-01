"""The first start without FreeCAD from a double-click: the page that offers to install it
(openfillet/desktop/first_run.py)."""

import json
import os
import re
import threading
import urllib.request

from openfillet.desktop import first_run

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(url, action, method="POST"):
    req = urllib.request.Request(url + action, data=b"" if method == "POST" else None, method=method)
    with OPENER.open(req, timeout=5) as r:
        return json.loads(r.read())


def wait_for(condition, timeout=5.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_install_through_the_page(tmp_path):
    found = []

    def install(say):
        say("Downloading FreeCAD (800 MB)")
        say("  50%  400 MB of 800 MB")
        found.append("engine")
        return str(tmp_path / "FreeCAD.AppImage")

    state = first_run.FirstRun(install=install, find=lambda: list(found), describe=lambda: "FreeCAD 1.0.2 (800 MB)")
    httpd = first_run.serve(state)
    try:
        url = httpd.url
        page = OPENER.open(url, timeout=5).read().decode()
        assert "Install FreeCAD for me" in page and "freecad.org" in page
        assert wait_for(lambda: call(url, "status", "GET")["offer"] == "FreeCAD 1.0.2 (800 MB)")
        assert call(url, "retry")["state"] == "ready"  # nothing found yet
        call(url, "install")
        assert state.wait(timeout=5)
        status = call(url, "status", "GET")
        assert status["state"] == "done" and "50%  400 MB of 800 MB" in status["lines"]
        # other paths, and the page without its secret, are not served
        base = re.match(r"(http://127\.0\.0\.1:\d+)/", url).group(1)
        try:
            OPENER.open(base + "/status", timeout=5)
            assert False, "served without the secret"
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
    from openfillet.installation import read_record

    assert read_record()["freecad"] == [{"path": str(tmp_path / "FreeCAD.AppImage"), "how": "download"}]


def test_a_failed_install_can_be_tried_again_or_cancelled():
    def install(say):
        raise RuntimeError("The download of FreeCAD failed: no network")

    state = first_run.FirstRun(install=install, find=lambda: [], describe=lambda: "FreeCAD")
    state.install()
    assert wait_for(lambda: state.state == "failed")
    assert "no network" in state.status()["lines"][-1]
    state.cancel()
    assert state.wait(timeout=1) is False


def test_offer_waits_for_freecad(tmp_path):
    installed = []
    state = first_run.FirstRun(install=lambda say: installed.append(1) or "/x", find=lambda: list(installed),
                               describe=lambda: "FreeCAD")
    opened = []

    def open_page(uri):  # the user's browser: follows the file to the page and clicks Install
        opened.append(uri)
        text = open(uri[len("file://"):] if os.name != "nt" else uri[len("file:///"):]).read()
        url = re.search(r'url=([^"]+)"', text).group(1)
        threading.Thread(target=lambda: call(url, "install"), daemon=True).start()

    assert first_run.offer(str(tmp_path / "first-run.html"), open_page, state, timeout=10) is True
    assert opened and opened[0].startswith("file:")


def test_offer_gives_up_when_left_alone(tmp_path):
    state = first_run.FirstRun(install=lambda say: None, find=lambda: [], describe=lambda: "FreeCAD")
    state.last_seen -= 100
    assert first_run.offer(str(tmp_path / "p.html"), lambda uri: None, state, timeout=0.01) is False
