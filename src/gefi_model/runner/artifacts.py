"""Keeps what a run produced, by digest, outside every guest. What comes back is compared with the receipt again."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from gefi_model.canonical import sha256_hex
from gefi_model.policy.common import SHA256, Denied, matching, path_key


def artifacts_match(receipt: Mapping[str, Any], artifacts: Mapping[str, bytes]) -> bool:
    """The same names, sizes and bytes as in the receipt, with nothing added or left out."""
    listed = {item["path"]: (item["sha256"], item["bytes"]) for item in receipt.get("artifacts", [])}
    return len(listed) == len(receipt.get("artifacts", [])) and listed == {
        name: (sha256_hex(content), len(content)) for name, content in artifacts.items()
    }


class ArtifactStore:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._folder = folder

    def keep(self, receipt: Mapping[str, Any], artifacts: Mapping[str, bytes]) -> None:
        if not artifacts_match(receipt, artifacts):
            raise Denied("artifact_integrity_failed")
        for content in artifacts.values():
            place = self._folder / sha256_hex(content)
            if place.exists() and self._read(place.name, len(content)) == content:
                continue
            fresh = place.with_name(f".{place.name}.{os.urandom(6).hex()}")
            with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            fresh.replace(place)  # A crash leaves an unused file, never half a file under a digest.

    def read(self, receipt: Mapping[str, Any]) -> dict[str, bytes]:
        """Everything the receipt lists, or a refusal. One changed file makes the whole output useless."""
        found = {}
        for item in receipt.get("artifacts", []):
            stored = matching(item["sha256"], SHA256)
            name = path_key(item["path"])
            if name in found:
                raise Denied("artifact_integrity_failed")
            content = self._read(stored, item["bytes"])
            if content is None:
                raise Denied("artifact_integrity_failed")
            found[name] = content
        return found

    def _read(self, name: str, size: int) -> bytes | None:
        try:
            descriptor = os.open(self._folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        try:
            held = os.fstat(descriptor)
            if not stat.S_ISREG(held.st_mode) or type(size) is not int or size < 0 or held.st_size != size:
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                content = handle.read(size + 1)  # never more than expected, however large the file became
        except OSError:
            return None
        finally:
            os.close(descriptor)
        return content if len(content) == size and hashlib.sha256(content).hexdigest() == name else None
