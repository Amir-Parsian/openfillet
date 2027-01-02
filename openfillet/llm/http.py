"""Minimal HTTP client on top of ``urllib`` (no third-party dependencies).

FreeCAD ships its own Python interpreter and installing packages into it is
awkward on every platform (AppImage, Windows installer, macOS bundle). This
module therefore only uses the standard library while still offering what an
LLM client needs: JSON POST, Server-Sent-Event streaming, retries with
back-off, proxies (via the usual ``HTTPS_PROXY`` variables), custom CA bundles
and cancellation from another thread.
"""

from __future__ import annotations

import http.client
import json
import os
import random
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


class CancelledError(Exception):
    """Raised when a request is cancelled through a :class:`CancelToken`."""


class HTTPStatusError(Exception):
    def __init__(self, status: int, body: str, headers: Optional[Dict[str, str]] = None):
        self.status = status
        self.body = body
        self.headers = headers or {}
        super().__init__("HTTP %s: %s" % (status, _short(body)))

    @property
    def retryable(self) -> bool:
        if self.headers.get("x-should-retry", "").lower() == "false":
            return False
        return self.status in RETRYABLE_STATUS

    def error_message(self) -> str:
        """Best-effort extraction of the provider's error message."""
        try:
            data = json.loads(self.body)
        except ValueError:
            return _short(self.body, 500)
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            err = data.get("error", data)
            if isinstance(err, dict):
                msg = err.get("message") or err.get("msg") or json.dumps(err)
                kind = err.get("type") or err.get("status") or err.get("code")
                return "%s: %s" % (kind, msg) if kind else str(msg)
            if isinstance(err, str):
                return err
        return _short(self.body, 500)


class CancelToken:
    """Thread-safe cancellation flag that can also abort an in-flight read."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._resources: list = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            resources, self._resources = self._resources, []
        for res in resources:
            try:
                res.close()
            except Exception:  # pragma: no cover - best effort
                pass

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelledError("cancelled")

    def wait(self, seconds: float) -> bool:
        """Sleep up to ``seconds``; returns True if cancelled meanwhile."""
        return self._event.wait(seconds)

    def register(self, resource: Any) -> None:
        with self._lock:
            self._resources.append(resource)
        if self._event.is_set():
            try:
                resource.close()
            except Exception:  # pragma: no cover
                pass

    def unregister(self, resource: Any) -> None:
        with self._lock:
            if resource in self._resources:
                self._resources.remove(resource)


def _short(text: str, limit: int = 300) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "..."


_ssl_context: Optional[ssl.SSLContext] = None


# The certificates macOS itself trusts, as a file. A Python from python.org has none of its own until its
# "Install Certificates" command has run, and does not look here.
MACOS_CA_FILE = "/etc/ssl/cert.pem"


def ssl_context() -> ssl.SSLContext:
    """SSL context honouring OPENFILLET_CA_BUNDLE / SSL_CERT_FILE / certifi, and on macOS the system's own
    certificates when Python brings none."""
    global _ssl_context
    if _ssl_context is None:
        cafile = os.environ.get("OPENFILLET_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
        if not cafile:
            try:  # bundled Pythons (macOS FreeCAD) often lack system certificates
                import certifi  # type: ignore

                cafile = certifi.where()
            except Exception:
                cafile = None
        try:
            _ssl_context = ssl.create_default_context(cafile=cafile)
        except Exception:
            _ssl_context = ssl.create_default_context()
        if sys.platform == "darwin" and not _ssl_context.cert_store_stats().get("x509_ca"):
            try:
                _ssl_context.load_verify_locations(cafile=MACOS_CA_FILE)
            except (OSError, ValueError):  # ssl.SSLError is an OSError
                pass  # the connection then fails with certificate_help's message
    return _ssl_context


def certificate_help(exc: BaseException) -> str:
    """What to do when a connection failed because the server's certificate could not be checked; "" for
    any other failure."""
    reason = getattr(exc, "reason", exc)
    if not isinstance(reason, ssl.SSLCertVerificationError):
        return ""
    return ("The server's certificate could not be checked. If this Python has no certificates, run "
            "\"%s\" -m pip install certifi. If your network uses its own certificate (a company proxy), set "
            "OPENFILLET_CA_BUNDLE to its .pem file." % (sys.executable or "python3"))


# Transport is injectable for tests: (method, url, headers, body, timeout) -> response
Opener = Callable[[urllib.request.Request, float], Any]


def _default_opener(req: urllib.request.Request, timeout: float) -> Any:
    if req.full_url.startswith("https"):
        return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())
    return urllib.request.urlopen(req, timeout=timeout)


class HttpClient:
    def __init__(
        self,
        timeout: float = 600.0,
        max_retries: int = 3,
        opener: Optional[Opener] = None,
        user_agent: str = "openfillet",
    ) -> None:
        self.timeout = timeout
        self.max_retries = max_retries
        self.opener = opener or _default_opener
        self.user_agent = user_agent

    # ------------------------------------------------------------------
    def _request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[Dict[str, Any]],
        cancel: Optional[CancelToken],
    ) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"User-Agent": self.user_agent, "Accept": "application/json, text/event-stream"}
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        hdrs.update({k: v for k, v in headers.items() if v is not None})

        attempt = 0
        while True:
            if cancel:
                cancel.raise_if_cancelled()
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            try:
                return self.opener(req, self.timeout)
            except urllib.error.HTTPError as exc:
                try:
                    text = exc.read().decode("utf-8", "replace")
                except Exception:
                    text = str(exc)
                err = HTTPStatusError(exc.code, text, {k.lower(): v for k, v in (exc.headers or {}).items()})
                if not err.retryable or attempt >= self.max_retries:
                    raise err
                delay = _retry_delay(attempt, err.headers.get("retry-after"))
            except (urllib.error.URLError, socket.timeout, ConnectionError) as exc:
                if cancel and cancel.cancelled:
                    raise CancelledError("cancelled")
                help_text = certificate_help(exc)
                if help_text or attempt >= self.max_retries:  # a certificate does not get better by waiting
                    raise ConnectionError("could not reach %s: %s%s" % (
                        url, getattr(exc, "reason", exc), ". " + help_text if help_text else ""))
                delay = _retry_delay(attempt, None)
            attempt += 1
            if cancel:
                if cancel.wait(delay):
                    raise CancelledError("cancelled")
            else:
                time.sleep(delay)

    # ------------------------------------------------------------------
    def get_json(self, url: str, headers: Dict[str, str], cancel: Optional[CancelToken] = None) -> Any:
        resp = self._request("GET", url, headers, None, cancel)
        with resp:
            return json.loads(resp.read().decode("utf-8"))

    def post_json(
        self, url: str, headers: Dict[str, str], body: Dict[str, Any], cancel: Optional[CancelToken] = None
    ) -> Any:
        resp = self._request("POST", url, headers, body, cancel)
        if cancel:
            cancel.register(resp)
        try:
            raw = resp.read().decode("utf-8")
        except Exception:
            if cancel and cancel.cancelled:
                raise CancelledError("cancelled")
            raise
        finally:
            if cancel:
                cancel.unregister(resp)
            resp.close()
        return json.loads(raw)

    def stream_sse(
        self, url: str, headers: Dict[str, str], body: Dict[str, Any], cancel: Optional[CancelToken] = None
    ) -> Iterator[Tuple[Optional[str], str]]:
        """POST and yield ``(event, data)`` pairs from a text/event-stream response."""
        resp = self._request("POST", url, headers, body, cancel)
        if cancel:
            cancel.register(resp)
        try:
            for item in iter_sse(_iter_lines(resp)):
                if cancel:
                    cancel.raise_if_cancelled()
                yield item
        except (OSError, ValueError, AttributeError, http.client.HTTPException) as exc:
            # Closing the socket from another thread surfaces as one of these.
            if cancel and cancel.cancelled:
                raise CancelledError("cancelled")
            if isinstance(exc, http.client.HTTPException):  # e.g. IncompleteRead: the server closed mid-chunk
                raise ConnectionError("connection lost while streaming: %r" % exc)
            raise
        finally:
            if cancel:
                cancel.unregister(resp)
            try:
                resp.close()
            except Exception:  # pragma: no cover
                pass


    def stream_lines(
        self, url: str, headers: Dict[str, str], body: Dict[str, Any], cancel: Optional[CancelToken] = None
    ) -> Iterator[str]:
        """POST and yield the non-empty lines of a streamed response (newline-delimited JSON, as Ollama's
        native API sends)."""
        resp = self._request("POST", url, headers, body, cancel)
        if cancel:
            cancel.register(resp)
        try:
            for line in _iter_lines(resp):
                if cancel:
                    cancel.raise_if_cancelled()
                if line.strip():
                    yield line
        except (OSError, ValueError, AttributeError):
            if cancel and cancel.cancelled:
                raise CancelledError("cancelled")
            raise
        finally:
            if cancel:
                cancel.unregister(resp)
            try:
                resp.close()
            except Exception:  # pragma: no cover
                pass


def _retry_delay(attempt: int, retry_after: Optional[str]) -> float:
    if retry_after:
        try:
            return min(float(retry_after), 60.0)
        except ValueError:
            pass
    return min(2 ** attempt, 30) * (0.75 + random.random() * 0.5)


def _iter_lines(resp: Any) -> Iterator[str]:
    for raw in resp:
        yield raw.decode("utf-8", "replace").rstrip("\r\n")


def iter_sse(lines: Iterator[str]) -> Iterator[Tuple[Optional[str], str]]:
    """Parse Server-Sent Events from an iterator of lines."""
    event: Optional[str] = None
    data_lines: list = []
    for line in lines:
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event, data_lines = None, []
            continue
        if line.startswith(":"):
            continue  # comment / keep-alive
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if name == "event":
            event = value
        elif name == "data":
            data_lines.append(value)
    if data_lines:
        yield event, "\n".join(data_lines)
