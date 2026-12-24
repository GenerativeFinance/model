"""Start one approved local runtime process and stop it again.

The executable and its libraries are hashed immediately before launch and must match the approved
profile. Arguments are built here from validated values, never from a shell string. The environment is rebuilt from
nothing, so variables such as `LLAMA_ARG_*` or a proxy cannot change the configuration, and offline switches are
always set.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.profiling.hardware import binary_identity

OFFLINE = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "LLAMA_ARG_OFFLINE": "1",
}
MAX_SOCKET_PATH = 100  # macOS allows 104 bytes including the terminator


def environment(home: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "HOME": str(home), "TMPDIR": str(home), **OFFLINE}


class RuntimeProcess:
    """A child process in its own session, with a private 0700 working directory that is removed on stop."""

    def __init__(self, executable: str | Path, expected_identity: str, parent: str | Path | None = None) -> None:
        self.executable = Path(executable)
        try:
            actual = binary_identity(self.executable)
        except OSError as error:
            raise Refusal("runtime_absent") from error
        if actual != expected_identity:
            raise Refusal("runtime_changed")
        self._dir = tempfile.TemporaryDirectory(prefix="gefi-", dir=parent)
        self.dir = Path(self._dir.name)
        self.process: subprocess.Popen[bytes] | None = None

    def socket_and_key(self) -> tuple[Path, Path]:
        socket_path, key_path = self.dir / "s.sock", self.dir / "key"
        if len(os.fsencode(socket_path)) > MAX_SOCKET_PATH:
            raise Refusal("socket_path_too_long")
        with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write(secrets.token_urlsafe(32) + "\n")
        return socket_path, key_path

    def start(self, arguments: Sequence[str], **pipes: int) -> subprocess.Popen[bytes]:
        # Runtime logs can contain prompts, so they are discarded rather than kept.
        streams: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            **pipes,
        }
        try:
            self.process = subprocess.Popen(  # noqa: S603 - an argument list for a verified executable
                [str(self.executable), *arguments],
                cwd=self.dir,
                env=environment(self.dir),
                start_new_session=True,
                close_fds=True,
                umask=0o077,
                **streams,
            )
        except OSError as error:
            raise Refusal("runtime_start_failed") from error
        return self.process

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self, grace: float = 5) -> None:
        if self.process is not None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self.process.pid, sig)  # the group outlives its leader if a helper was forked
                try:
                    self.process.wait(grace)
                    if sig == signal.SIGTERM:
                        continue
                except subprocess.TimeoutExpired:
                    pass
            for stream in (self.process.stdin, self.process.stdout):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()
        self._dir.cleanup()
