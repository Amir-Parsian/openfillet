"""HTTPS with a Python that has no certificates of its own (python.org's on macOS): no network."""

import ssl
import sys
import urllib.error

import pytest

from openfillet import cli
from openfillet.desktop import install_freecad
from openfillet.llm import http


class Context:
    """Stands in for an SSL context; ``trusted`` is the number of certificates it starts with."""

    def __init__(self, trusted):
        self.trusted, self.loaded = trusted, []

    def cert_store_stats(self):
        return {"x509": self.trusted, "crl": 0, "x509_ca": self.trusted}

    def load_verify_locations(self, cafile=None):
        self.loaded.append(cafile)


@pytest.fixture
def python_with(monkeypatch):
    """``python_with(trusted, platform)``: this Python's default context trusts that many certificates."""
    def setup(trusted, platform="darwin"):
        made = []

        def create(cafile=None):
            made.append((cafile, Context(99 if cafile else trusted)))
            return made[-1][1]

        monkeypatch.setattr(http, "_ssl_context", None)
        monkeypatch.setattr(http.ssl, "create_default_context", create)
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setitem(sys.modules, "certifi", None)  # not installed
        for name in ("OPENFILLET_CA_BUNDLE", "SSL_CERT_FILE"):
            monkeypatch.delenv(name, raising=False)
        return made
    return setup


def untrusted():
    return urllib.error.URLError(ssl.SSLCertVerificationError(1, "unable to get local issuer certificate"))


def test_macos_certificates_are_used_when_python_has_none(python_with):
    python_with(0)
    assert http.ssl_context().loaded == ["/etc/ssl/cert.pem"]


def test_certificates_python_has_are_left_alone(python_with, monkeypatch):
    python_with(140)
    assert http.ssl_context().loaded == []
    python_with(0, platform="linux")  # Linux may read its folder of certificates only when it connects
    assert http.ssl_context().loaded == []
    made = python_with(0)
    monkeypatch.setenv("OPENFILLET_CA_BUNDLE", "/company.pem")  # the user's choice is not added to
    assert http.ssl_context().loaded == [] and made[0][0] == "/company.pem"


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the certificates of macOS")
def test_the_macos_file_holds_certificates():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=http.MACOS_CA_FILE)
    assert context.cert_store_stats()["x509_ca"] > 50


def test_an_unchecked_certificate_fails_at_once_and_says_what_to_do():
    calls = []

    def opener(req, timeout):
        calls.append(req.full_url)
        raise untrusted()

    with pytest.raises(ConnectionError) as failed:
        http.HttpClient(opener=opener).get_json("https://api.example.com/v1/models", {})
    assert len(calls) == 1  # no retries
    text = str(failed.value)
    assert "unable to get local issuer certificate" in text and "-m pip install certifi" in text
    assert sys.executable in text and "OPENFILLET_CA_BUNDLE" in text
    assert http.certificate_help(urllib.error.URLError("no route to host")) == ""


def test_models_prints_a_failure_as_one_line(tmp_path, capsys, monkeypatch):
    class Provider:
        def list_models(self):
            raise ConnectionError("could not reach http://localhost:11434: refused")

    monkeypatch.setattr("openfillet.copilot.make_provider", lambda profile: Provider())
    assert cli.main(["--config", str(tmp_path / "config.json"), "models", "--profile", "ollama"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == "Could not list the models: could not reach http://localhost:11434: refused\n"


def test_the_freecad_download_uses_the_same_certificates(monkeypatch):
    context, used = object(), []

    def urlopen(req, timeout=None, context=None):
        used.append(context)
        raise untrusted()

    monkeypatch.setattr(http, "_ssl_context", context)
    monkeypatch.setattr(install_freecad.urllib.request, "urlopen", urlopen)
    with pytest.raises(install_freecad.InstallError, match="-m pip install certifi"):
        install_freecad.fetch_release()
    with pytest.raises(urllib.error.URLError):
        install_freecad._open_url("https://github.com/x.dmg")
    assert used == [context, context]
