"""Atomic local writes for derived documents."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from gefi_model.canonical import digest


def seal(document: dict[str, Any]) -> dict[str, Any]:
    """`document` with `digest` set to the SHA-256 of the canonical bytes of every other field."""
    body = {key: value for key, value in document.items() if key != "digest"}
    return {**body, "digest": digest(body)}


def is_sealed(document: Any) -> bool:
    return isinstance(document, dict) and "digest" in document and seal(document)["digest"] == document["digest"]


def pretty(document: Any) -> bytes:
    return (json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()


def sync_folder(folder: Path) -> None:
    """After a rename: the new name is on the disk too."""
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_atomic(path: Path, data: bytes) -> None:
    """Write beside the target, fsync, then rename. A reader sees the old file or the new one, never a part."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        sync_folder(path.parent)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
