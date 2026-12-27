"""Whether private state lies on encrypted storage. "Could not be shown" is never reported as encrypted."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from gefi_model.contracts.common import Identifier, Model, Timestamp
from gefi_model.knowledge.policy import AdmissionPolicy, Refused, require

Shown = Literal["volume", "filesystem", "attested", "not_shown"]
ENCRYPTING = frozenset({"ecryptfs", "fuse.gocryptfs", "fuse.cryfs", "fuse.encfs"})


class Attestation(Model):
    """A rights officer states that the volume is encrypted, for systems where this code cannot see it."""

    method: Identifier
    attested_by: Identifier
    expires_at: Timestamp


def _filesystem(path: Path, mounts: str) -> str | None:
    """Type of the filesystem that holds `path`: the longest mount point wins, and a later mount hides an earlier."""
    best: tuple[int, str] | None = None
    for line in mounts.splitlines():
        parts = line.split(" ")
        if "-" not in parts[6:]:
            continue
        point = Path(parts[4].replace("\\040", " "))
        if path.is_relative_to(point) and (best is None or len(point.parts) >= best[0]):
            best = (len(point.parts), parts[parts.index("-", 6) + 1])
    return best[1] if best else None


def _encrypted_device(device: Path, depth: int = 0) -> bool:
    """dm-crypt itself, or a mapping whose every lower device is encrypted, such as LVM on LUKS."""
    try:
        if (device / "dm" / "uuid").read_text().startswith("CRYPT-"):
            return True
        below = list((device / "slaves").iterdir())
    except OSError:
        return False
    return bool(below) and depth < 8 and all(_encrypted_device(d.resolve(), depth + 1) for d in below)


def encryption(
    directory: Path, policy: AdmissionPolicy, *, now: str, proc: Path = Path("/proc"), sys: Path = Path("/sys")
) -> Shown:
    directory = directory.resolve()
    try:
        device = os.stat(directory).st_dev
        if _encrypted_device((sys / "dev" / "block" / f"{os.major(device)}:{os.minor(device)}").resolve()):
            return "volume"
        if _filesystem(directory, (proc / "self" / "mountinfo").read_text()) in ENCRYPTING:
            return "filesystem"
    except OSError:
        pass  # Not Linux, or not visible. Only a person can say it then.
    file = directory / "encryption.json"
    if not file.exists():
        return "not_shown"
    try:
        found = Attestation.model_validate_json(json.dumps(json.loads(file.read_text(encoding="utf-8"))))
    except (OSError, ValueError, ValidationError):
        raise Refused("attestation_invalid") from None
    policy.check("rights_officers", found.attested_by)
    require(found.expires_at > now, "attestation_expired")
    return "attested"
