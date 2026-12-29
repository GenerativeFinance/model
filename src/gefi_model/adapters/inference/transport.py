"""HTTP over a protected local endpoint. There is no code path to any other host.

An endpoint is a UNIX socket in a directory only this user can enter, or a literal loopback address with a bearer key.
Names such as `localhost` are refused because they resolve through configuration. `http.client` ignores proxy
variables and does not follow redirects.
"""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import os
import re
import socket
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, strict_loads

MAX_JSON = 4 << 20
MAX_LINE = 1 << 20
MAX_STREAM = 32 << 20


def wire_loads(raw: bytes) -> Any:
    """JSON from a runtime. If it cannot be read, the runtime's state is unknown and the session must unload it."""
    try:
        return strict_loads(raw)
    except Refusal as error:
        raise Refusal("transport_event_malformed") from error


def private_path(path: str | Path, *, directory: bool = False) -> Path:
    """Refuse anything another account could read or replace."""
    try:
        info = os.lstat(path)
    except OSError as error:
        raise Refusal("private_path_unavailable") from error
    kind_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not kind_ok or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise Refusal("private_path_exposed")
    return Path(path)


class Endpoint:
    def __init__(self, url: str, key_file: str | Path | None = None) -> None:
        self.path: Path | None = None
        self.address: tuple[str, int] | None = None
        if url.startswith("unix:"):
            self.path = Path(url[5:])
            if not self.path.is_absolute() or self.path.suffix != ".sock":
                raise Refusal("endpoint_malformed")
            private_path(self.path.parent, directory=True)
        else:
            match = re.fullmatch(r"http://(\[[0-9a-f:]+\]|[0-9.]+):([0-9]{1,5})", url)
            try:
                loopback = match is not None and ipaddress.ip_address(match[1].strip("[]")).is_loopback
            except ValueError:
                loopback = False
            if match is None or not loopback or not 0 < int(match[2]) < 65536:
                raise Refusal("endpoint_not_loopback")
            if key_file is None:
                raise Refusal("endpoint_unauthenticated")
            self.address = (match[1].strip("[]"), int(match[2]))
        self.key: str | None = None
        if key_file is not None:
            key = private_path(key_file).read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", key):
                raise Refusal("endpoint_key_weak")
            self.key = key

    def connect(self, timeout: float) -> socket.socket:
        if self.address:
            return socket.create_connection(self.address, timeout)
        if self.path is None:
            raise Refusal("endpoint_malformed")
        private_path(self.path.parent, directory=True)
        link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        link.settimeout(timeout)
        try:
            link.connect(str(self.path))
        except OSError:
            link.close()
            raise
        return link


class HttpTransport:
    """One request at a time. `cancel` may be called from another thread and closes the active socket."""

    def __init__(self, endpoint: Endpoint) -> None:
        self.endpoint = endpoint
        self._lock = threading.Lock()
        self._active: socket.socket | None = None

    def cancel(self) -> None:
        with self._lock:
            if self._active is not None:
                with contextlib.suppress(OSError):
                    self._active.shutdown(socket.SHUT_RDWR)

    def _open(self, method: str, path: str, body: Record | None, timeout: float) -> Any:
        connection = http.client.HTTPConnection("localhost")
        try:
            link = self.endpoint.connect(timeout)
            vars(connection)["sock"] = link  # already connected; http.client then never opens its own
            with self._lock:
                self._active = link
            headers = {"Content-Type": "application/json", "Connection": "close"}
            if self.endpoint.key:
                headers["Authorization"] = f"Bearer {self.endpoint.key}"
            connection.request(method, path, None if body is None else json.dumps(body).encode(), headers)
            return connection, connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            self._close(connection)
            raise Refusal(
                "transport_timeout" if isinstance(error, TimeoutError) else "transport_unavailable"
            ) from error

    def _close(self, connection: Any) -> None:
        with self._lock:
            self._active = None
        connection.close()

    def call(self, method: str, path: str, body: Record | None = None, *, timeout: float) -> tuple[int, Any]:
        """Return (status, parsed JSON)."""
        connection, reply = self._open(method, path, body, timeout)
        try:
            raw = reply.read(MAX_JSON + 1)
        except (OSError, http.client.HTTPException) as error:
            raise Refusal(
                "transport_timeout" if isinstance(error, TimeoutError) else "transport_interrupted"
            ) from error
        finally:
            self._close(connection)
        if len(raw) > MAX_JSON:
            raise Refusal("transport_response_too_large")
        if reply.getheader("Content-Type", "").split(";")[0].strip() != "application/json":
            raise Refusal("transport_content_type")
        return reply.status, wire_loads(raw)

    def events(self, path: str, body: Record, *, timeout: float) -> Iterator[Any]:
        """Yield JSON payloads. Validate the unique `[DONE]` marker and the rest of the response body."""
        deadline = time.monotonic() + timeout
        connection, reply = self._open("POST", path, body, timeout)
        try:
            if reply.status != 200:
                raise Refusal(f"transport_status:{reply.status}")
            if reply.getheader("Content-Type", "").split(";")[0].strip() != "text/event-stream":
                raise Refusal("transport_content_type")
            size, ended = 0, False
            while line := reply.readline(MAX_LINE + 1):
                if time.monotonic() >= deadline:
                    raise Refusal("transport_timeout")
                size += len(line)
                if len(line) > MAX_LINE or size > MAX_STREAM:
                    raise Refusal("transport_response_too_large")
                if ended and line.strip() and not line.startswith(b":"):
                    raise Refusal("transport_event_after_end")
                if line.startswith(b"error:"):
                    raise Refusal("transport_server_error")
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    ended = True
                    continue
                event = wire_loads(data)
                if not isinstance(event, dict) or "error" in event:
                    raise Refusal("transport_server_error")
                yield event
            if not ended:
                raise Refusal("transport_interrupted")
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise Refusal(
                "transport_timeout" if isinstance(error, TimeoutError) else "transport_interrupted"
            ) from error
        finally:
            self._close(connection)
