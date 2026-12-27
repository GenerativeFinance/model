"""Finds the packages that an unpacked image really holds, and compares them with its contract.

The contract is a statement of its builder. This looks at the files. Only cargo keeps the digest of the lock beside an
unpacked package, so only there the bytes are compared with it. For Python and npm the name and the version are all that
an installed package still says: that its files are the ones from the registry stays the builder's and reviewer's word.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from collections.abc import Iterable, Iterator
from email.parser import BytesHeaderParser
from pathlib import Path

from gefi_model.runner.dependencies import LockedPackage

UNREADABLE = "unreadable"


def differences(root: Path, listed: Iterable[LockedPackage]) -> tuple[str, ...]:
    """What the contract and the files disagree about. Empty means that both name the same packages."""
    wanted: dict[tuple[str, str], str] = {(item.ecosystem, item.package): item.integrity for item in listed}
    found: dict[tuple[str, str], str | None] = {}
    wrong = []
    for ecosystem, package, integrity in _packages(root):
        if package is None:
            wrong.append(f"{ecosystem} {integrity} cannot be read")
        else:
            found[ecosystem, package] = integrity
            if integrity is not None and wanted.get((ecosystem, package)) not in (None, integrity):
                wrong.append(f"{ecosystem} {package} has other bytes")
    wrong += [f"{ecosystem} {package} is not in the contract" for ecosystem, package in found.keys() - wanted.keys()]
    wrong += [f"{ecosystem} {package} is not in the image" for ecosystem, package in wanted.keys() - found.keys()]
    return tuple(sorted(wrong))


def _packages(root: Path) -> Iterator[tuple[str, str | None, str | None]]:
    for place, folders, files in os.walk(root):
        folder = Path(place)
        above = folder.parent.name if folder.parent.name != "" else ""
        scoped = above.startswith("@") and folder.parent.parent.name == "node_modules"
        if ".cargo-checksum.json" in files:
            yield _crate(folder, folders, files)
        elif folder.name.endswith((".dist-info", ".egg-info")):
            yield _python(folder)
        elif (above == "node_modules" and not folder.name.startswith((".", "@"))) or scoped:
            yield _npm(folder)
        yield from (("pypi", None, name) for name in files if name.endswith((".egg-info", ".egg", ".egg-link")))


def _python(folder: Path) -> tuple[str, str | None, str | None]:
    try:
        head = BytesHeaderParser().parsebytes((folder / "METADATA").read_bytes())
        name = re.sub(r"[-_.]+", "-", str(head["Name"])).lower()
        if head["Name"] and head["Version"]:
            return "pypi", f"{name}@{head['Version']}", None
    except OSError:
        pass
    return "pypi", None, folder.name


def _npm(folder: Path) -> tuple[str, str | None, str | None]:
    try:
        body = json.loads((folder / "package.json").read_bytes())
        if isinstance(body["name"], str) and isinstance(body["version"], str):
            return "npm", f"{body['name']}@{body['version']}", None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "npm", None, folder.name


def _crate(folder: Path, folders: list[str], files: list[str]) -> tuple[str, str | None, str | None]:
    """A vendored crate. cargo ignores a file that the checksum list does not name, and this does not."""
    try:
        sums = json.loads((folder / ".cargo-checksum.json").read_bytes())
        about = tomllib.loads((folder / "Cargo.toml").read_text("utf-8"))["package"]
        held = {
            Path(place, name).relative_to(folder).as_posix() for place, _, names in os.walk(folder) for name in names
        } - {".cargo-checksum.json"}
        if held == set(sums["files"]) and all(
            hashlib.sha256((folder / name).read_bytes()).hexdigest() == value for name, value in sums["files"].items()
        ):
            return "cargo", f"{about['name']}@{about['version']}", f"sha256:{sums['package']}"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return "cargo", None, folder.name
