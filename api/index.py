"""Vercel serverless entrypoint for the Vera workspace.

Vercel serves ``static/`` as static assets (see ``vercel.json``) and routes
everything else here.  This module reuses the existing ``Handler``
(BaseHTTPRequestHandler) request logic unchanged by driving ``do_<METHOD>``
method-by-method with a buffered fake socket — no second implementation of
auth/routing to drift out of sync.

Cloud-mode invariants enforced here and in ``server.py``:

* PostgreSQL only (``DATABASE_URL``); no ephemeral SQLite fallback.
* No unauthenticated master setup over HTTP (403 in cloud mode).
* Upload / OCR / extraction / file-download endpoints return an explicit
  501 instead of touching the local filesystem.
* The repository root, ``data/`` and ``.git`` are never served: Vercel only
  publishes the ``static`` output directory plus this function.

One ``WorkspaceService`` is created per warm function instance and reused
across invocations; every database operation opens a short-lived pooled
connection, so persistence survives cold starts (verified by tests against a
disposable Postgres).
"""

from __future__ import annotations

import io
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

LOGGER = logging.getLogger("vera.vercel")

_service = None
_service_lock = threading.Lock()


def _get_service():
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                import server as server_module

                config = server_module.Config.defaults()
                # Fail closed: cloud mode + missing DATABASE_URL raises here
                # instead of silently using a local SQLite file.
                _service = server_module.WorkspaceService(config)
    return _service


class _BufferedSocket(io.RawIOBase):
    """Fake connection whose writable buffer is a BytesIO.

    ``BaseHTTPRequestHandler`` writes through ``self.wfile`` (a buffered
    writer obtained via ``connection.makefile('wb')``), so expose that buffer
    directly as the write target.
    """

    def __init__(self) -> None:
        self.buffer = io.BytesIO()

    def write(self, data) -> int:
        return self.buffer.write(data)

    def writable(self) -> bool:
        return True

    def sendall(self, data: bytes) -> None:
        self.buffer.write(data)

    def send(self, data: bytes) -> int:
        return self.buffer.write(data)

    def makefile(self, mode="rb", buffering=None):  # noqa: ARG002 - stdlib shape
        if "b" in mode and "r" in mode:
            return self.buffer
        return self.buffer

    def settimeout(self, timeout) -> None:  # noqa: ARG002
        return None

    def setblocking(self, flag) -> None:  # noqa: ARG002
        return None

    def shutdown(self, how) -> None:  # noqa: ARG002
        return None

    def close(self) -> None:
        return None

    def gettimeout(self):
        return None


class _FakeServer:
    """Minimal stand-in for WorkspaceHTTPServer used by Handler.service."""

    def __init__(self, service, host: str, port: int):
        self.service = service
        self.server_address = (host, port)
        self.daemon_threads = True


def _environ_headers(environ: dict) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            name = "-".join(part.title() for part in key[5:].split("_"))
            headers.append((name, value))
        elif key in ("CONTENT_TYPE", "CONTENT_LENGTH"):
            name = "-".join(part.title() for part in key.split("_"))
            headers.append((name, value))
    return headers


def _parse_response(raw: bytes, method: str) -> tuple[str, list[tuple[str, str]], bytes]:
    head, _, body = raw.partition(b"\r\n\r\n")
    if not _:
        head, _, body = raw.partition(b"\n\n")
    lines = head.decode("iso-8859-1", "replace").splitlines()
    status_line = lines[0] if lines else "HTTP/1.1 500 Internal Server Error"
    status = status_line.split(" ", 2)[1] if len(status_line.split(" ")) >= 2 else "500"
    reason = status_line.split(" ", 2)[2] if len(status_line.split(" ")) >= 3 else "Error"
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            headers.append((name.strip(), value.strip()))
    if method == "HEAD":
        body = b""
    return f"{status} {reason}", headers, body


def application(environ: dict[str, Any], start_response):
    """WSGI entrypoint (Vercel Python runtime)."""
    method = (environ.get("REQUEST_METHOD") or "GET").upper()
    path = environ.get("PATH_INFO") or "/"
    query = environ.get("QUERY_STRING") or ""
    request_uri = path + (f"?{query}" if query else "")

    # WSGI supplies a decoded stream, not raw HTTP chunk frames. Vercel may
    # also mirror CONTENT_LENGTH as HTTP_CONTENT_LENGTH. Rebuild one header.
    def reject(status):
        start_response(status, [("Content-Type", "application/json")])
        return [b'{"error":{"code":"invalid_body_length"}}']

    lengths = {str(environ[k]).strip() for k in ("CONTENT_LENGTH", "HTTP_CONTENT_LENGTH")
               if environ.get(k) not in (None, "")}
    raw = next(iter(lengths), "0")
    if len(lengths) > 1 or len(raw) > 12 or not raw.isascii() or not raw.isdigit():
        return reject("400 Bad Request")
    limit = 5 * 1024 * 1024
    length = int(raw)
    if length > limit:
        return reject("413 Payload Too Large")
    stream = environ["wsgi.input"]
    if lengths:
        body = stream.read(length) if length else b""
        if len(body) != length:
            return reject("400 Bad Request")
    elif environ.get("wsgi.input_terminated") or environ.get("HTTP_TRANSFER_ENCODING", "").lower() == "chunked":
        body = stream.read(limit + 1)
        if len(body) > limit:
            return reject("413 Payload Too Large")
    else:
        body = b""
    environ = environ.copy()
    for key in ("HTTP_TRANSFER_ENCODING", "HTTP_CONTENT_LENGTH", "HTTP_CONTENT_TYPE"):
        environ.pop(key, None)
    environ["CONTENT_LENGTH"] = str(len(body))

    host_header = environ.get("HTTP_HOST") or environ.get("SERVER_NAME") or "localhost"
    host_name = host_header.split(":")[0] or "localhost"
    try:
        port = int(host_header.rsplit(":", 1)[1]) if ":" in host_header else 443
    except ValueError:
        port = 443

    import server as server_module

    sock = _BufferedSocket()
    if not os.environ.get("DATABASE_URL"):
        start_response("503 Service Unavailable", [("Content-Type", "application/json"), ("Cache-Control", "no-store")])
        return [b'{"error":{"code":"database_not_configured","message":"Database belum dikonfigurasi."}}']
    fake_server = _FakeServer(_get_service(), host_name, port)
    handler = server_module.Handler.__new__(server_module.Handler)
    handler.connection = sock
    # The handler reads the request body from rfile and writes the response
    # to wfile, so these MUST be different buffers.  rfile must be positioned
    # exactly at the body: BaseHTTPRequestHandler normally consumed the
    # request line and headers during handle_one_request(), and _read_body()
    # reads Content-Length bytes from the *current* rfile position.  Putting
    # the request line back into rfile here would shift the body.
    handler.rfile = io.BytesIO(body)
    handler.wfile = sock.buffer
    handler.server = fake_server
    handler.client_address = (environ.get("REMOTE_ADDR") or "", 0)
    handler.command = method
    handler.path = request_uri
    handler.requestline = f"{method} {request_uri} HTTP/1.1"
    handler.request_version = "HTTP/1.1"
    handler.close_connection = True
    # Build headers the stdlib way so _validate_host_header etc. see a message.
    from email import policy as email_policy
    from email.parser import BytesParser

    header_bytes = b"".join(
        f"{name}: {value}\r\n".encode("utf-8")
        for name, value in _environ_headers(environ)
    )
    handler.headers = BytesParser(policy=email_policy.default).parsebytes(header_bytes)

    dispatch = getattr(handler, f"do_{method}", None)
    if dispatch is None:
        start_response("405 Method Not Allowed", [("Content-Type", "application/json")])
        return [b'{"error":{"code":"method_not_allowed","message":"Metode tidak diizinkan."}}']
    try:
        dispatch()
    except Exception:  # Handler._dispatch already maps errors to JSON responses.
        LOGGER.exception("Unhandled error in Vercel handler")
        start_response("500 Internal Server Error", [("Content-Type", "application/json")])
        return [b'{"error":{"code":"internal_error","message":"Kesalahan internal server."}}']

    status, headers, response_body = _parse_response(sock.buffer.getvalue(), method)
    # Content-Length is recomputed by the platform; drop any stale value.
    headers = [(k, v) for k, v in headers if k.casefold() != "content-length"]
    start_response(status, headers)
    return [response_body]


app = application

__all__ = ["app", "application"]
