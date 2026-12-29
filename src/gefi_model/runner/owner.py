"""Who started something on this host, so that nobody ends the work of somebody else.

A process number alone names nobody, because the system uses it again. The number, the moment the process began, its
process namespace and the boot of the host name one process for good.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

State = Literal["own", "alive", "gone", "unknown"]
_FORM = re.compile(r"([0-9]{1,10})x([0-9]{1,20})x([0-9]{1,20})x([0-9a-f]{32})")


def _process_start(pid: int) -> int | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        return None if fields[0] in "ZX" else int(fields[19])
    except (FileNotFoundError, ProcessLookupError):
        return None


def _began(pid: int) -> int | None:
    """The start tick for a readable process, or None when no start tick could be read."""
    try:
        return _process_start(pid)
    except (OSError, IndexError, ValueError):
        return None


def _host() -> tuple[str, str]:
    """The boot and the process namespace. A number means something only together with both."""
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
    return boot, os.readlink("/proc/self/ns/pid").strip("pid:[]")


@dataclass(frozen=True)
class Owner:
    pid: int
    began: int
    namespace: str
    boot: str

    @classmethod
    def here(cls) -> Owner | None:
        """This process, or None on a system that does not say when a process began."""
        try:
            boot, namespace = _host()
        except OSError:
            return None
        began = _began(os.getpid())
        return None if began is None else cls(os.getpid(), began, namespace, boot)

    @classmethod
    def parse(cls, text: object) -> Owner | None:
        found = _FORM.fullmatch(text) if isinstance(text, str) else None
        return None if found is None else cls(int(found[1]), int(found[2]), found[3], found[4])

    def __str__(self) -> str:
        return f"{self.pid}x{self.began}x{self.namespace}x{self.boot}"

    def state(self) -> State:
        """`gone` only if that is certain. A process in another namespace cannot be seen from here: `unknown`."""
        here = Owner.here()
        if here is None:
            return "unknown"
        if self == here:
            return "own"
        if self.boot != here.boot:
            return "gone"
        if self.namespace != here.namespace:
            return "unknown"
        try:
            return "alive" if _process_start(self.pid) == self.began else "gone"
        except (OSError, IndexError, ValueError):
            return "unknown"
