"""Compares lock files with the packages of an image, as text and without a network.

A guest cannot install anything, so a lock that asks for other bytes than the image holds would test something else than
it says. Only registry packages with a digest count. A source that a registry does not vouch for, a missing digest and a
package that runs code while it installs are refused.
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import Field

from gefi_model.contracts.common import Model
from gefi_model.errors import ContractError
from gefi_model.profiles.operations.release import PackageId, pnpm_packages

Ecosystem = Literal["pypi", "npm", "cargo"]
Integrity = Annotated[str, Field(pattern=r"^(?:sha256:[0-9a-f]{64}|sha512-[A-Za-z0-9+/]{86}==)$(?!\n)")]
LOCKS = ("uv.lock", "package-lock.json", "pnpm-lock.yaml", "Cargo.lock")
MAX_LOCK = 8 * 1024 * 1024

_INTEGRITY = re.compile(r"sha256:[0-9a-f]{64}|sha512-[A-Za-z0-9+/]{86}==")
_PYPI, _FILES, _NPM = "https://pypi.org/simple", "https://files.pythonhosted.org/", "https://registry.npmjs.org/"
_CRATES = "registry+https://github.com/rust-lang/crates.io-index"
_SECTION = re.compile(r"^([a-zA-Z]+):", re.MULTILINE)
_ENTRY = re.compile(r"^  '?([^\s'][^']*?)'?:(?: \{\})?$", re.MULTILINE)
# Sections of pnpm-lock.yaml that do not change which bytes are installed, or that are read below.
_KNOWN = {"lockfileVersion", "settings", "catalogs", "overrides", "importers", "packages", "snapshots", "time"}
_KNOWN |= {"ignoredOptionalDependencies"}
_LOCAL = re.compile(r"\b(?:file|link|git|git\+\w+|https?|ssh|github|workspace):[^\s'\"}]*")


class LockedPackage(Model):
    ecosystem: Ecosystem
    package: PackageId = Field(description="Name and version, as name@version.")
    integrity: Integrity


@dataclass(frozen=True)
class Wanted:
    ecosystem: Ecosystem
    package: str
    integrities: frozenset[str]
    optional: bool = False  # for another platform, for example


@dataclass(frozen=True)
class DependencyFinding:
    code: str
    detail: str


class _Reader:
    def __init__(self, path: str) -> None:
        self.path = path
        self.packages: list[Wanted] = []
        self.findings: list[DependencyFinding] = []
        self.local = 0  # packages of the tree itself

    def note(self, code: str, detail: str) -> None:
        self.findings.append(DependencyFinding(code, f"{self.path}: {detail}"[:500]))

    def add(self, ecosystem: Ecosystem, package: str, integrities: Iterable[object], *, optional: bool = False) -> None:
        found = list(integrities)
        if not found or not all(isinstance(item, str) and _INTEGRITY.fullmatch(item) for item in found):
            self.note("integrity_missing", f"{package} has no digest that can be checked.")
            return
        self.packages.append(Wanted(ecosystem, package, frozenset(map(str, found)), optional))

    def uv(self, text: str) -> None:
        lock = tomllib.loads(text)
        if lock.get("version") != 1:
            self.note("lock_unsupported", "Only version 1 of uv.lock is understood.")
            return
        for entry in lock.get("package", []):
            name, source = f"{entry['name']}@{entry.get('version', '0')}", entry.get("source", {})
            if source in ({"editable": "."}, {"virtual": "."}):  # the project itself, which the run gets as its tree
                continue
            files = [*entry.get("wheels", []), *([entry["sdist"]] if "sdist" in entry else [])]
            if source != {"registry": _PYPI} or any(not str(f.get("url")).startswith(_FILES) for f in files):
                self.note("source_forbidden", f"{name} does not come from the registry.")
            elif not entry.get("wheels"):
                self.note("install_runs_code", f"{name} has no wheel, so installing it runs its build.")
            else:
                self.add("pypi", name, (f.get("hash") for f in files))

    def npm(self, text: str) -> None:
        lock = json.loads(text)
        if lock.get("lockfileVersion") not in (2, 3):
            self.note("lock_unsupported", "Only versions 2 and 3 of package-lock.json are understood.")
            return
        for place, entry in lock["packages"].items():
            if not place:
                continue
            name = f"{entry.get('name', place.rpartition('node_modules/')[2])}@{entry.get('version')}"
            if entry.get("link") or not str(entry.get("resolved")).startswith(_NPM):
                self.note("source_forbidden", f"{name} does not come from the registry.")
            elif entry.get("hasInstallScript"):
                self.note("install_runs_code", f"{name} runs a script when it is installed.")
            else:
                optional = bool(entry.get("optional") or entry.get("devOptional"))
                self.add("npm", name, [entry.get("integrity")], optional=optional)

    def pnpm(self, text: str) -> None:
        marks = [(match[1], match.start()) for match in _SECTION.finditer(text)]
        ends = [start for _, start in marks[1:]] + [len(text)]
        parts = {name: text[start:end] for (name, start), end in zip(marks, ends, strict=True)}
        if len(parts) != len(marks) or not re.match(r"lockfileVersion: '?9\.0'?\n", text) or "packages" not in parts:
            self.note("lock_unsupported", "Only version 9.0 of pnpm-lock.yaml is understood.")
            return
        if re.search(r"^(?![a-zA-Z]+:)\S", text, re.MULTILINE) or any(
            _strange(parts[name]) for name in ("packages", "snapshots", "importers") if name in parts
        ):
            self.note("lock_unsupported", "The file is not laid out as pnpm writes it, so entries could be missed.")
            return
        if "patchedDependencies" in parts or "(patch_hash=" in text:
            self.note("source_forbidden", "A package is changed by a patch, so its digest says nothing about its code.")
        if strange := sorted(parts.keys() - _KNOWN - {"patchedDependencies"}):
            self.note("lock_unsupported", f"This reader does not know what {', '.join(strange)} changes.")
        for folder, body in _entries(parts.get("importers", "")):
            for target in _LOCAL.findall(re.sub(r"(?m)^ *specifier:.*$", "", body)):
                inside = posixpath.normpath(posixpath.join(folder, target.partition(":")[2]))
                if not target.startswith("link:") or inside.startswith(("..", "/")):
                    self.note("source_forbidden", f"{folder} depends on {target}, which is no registry package.")
        used = {name.partition("(")[0]: "\n    optional: true" in body for name, body in _entries(parts["snapshots"])}
        for name, body in _entries(parts["packages"]):
            resolution = re.search(r"^    resolution: \{integrity: [^,}\s]+\}$", body, re.MULTILINE)
            if "\n    requiresBuild: true" in body:
                self.note("install_runs_code", f"{name} runs a script when it is installed.")
            elif resolution is None:  # a tarball, a commit, or a spelling that this reader does not know
                known = "integrity:" in body or "resolution:" in body
                self.note("source_forbidden" if known else "integrity_missing", f"{name} is not a plain package.")
            else:
                read = pnpm_packages(f"  '{name}':\n{resolution[0]}\n")
                self.add("npm", name, (item.integrity for item in read), optional=used.get(name, False))

    def cargo(self, text: str) -> None:
        """Checksums and sources only. The lock does not say which crates run code while they are built.

        A build script or a procedural macro runs in the guest, with the rights of the code under test. A package
        without a source is part of the tree, or at a path that the guest does not have, and then the build fails.
        """
        lock = tomllib.loads(text)
        if lock.get("version") not in (3, 4) or lock.keys() - {"version", "package", "patch"}:
            self.note("lock_unsupported", "Only versions 3 and 4 of Cargo.lock are understood.")
            return
        if "patch" in lock:
            self.note("source_forbidden", "The lock names a patch that no package uses, so what was meant is unclear.")
        for entry in lock["package"]:
            name, source = f"{entry['name']}@{entry['version']}", entry.get("source")
            if source is None and "checksum" not in entry and "replace" not in entry:
                self.local += 1
            elif source != _CRATES or "replace" in entry:
                self.note("source_forbidden", f"{name} does not come from the registry.")
            else:
                self.add("cargo", name, [f"sha256:{entry.get('checksum')}"])


def _strange(section: str) -> bool:
    """Whether a line could be an entry that `_ENTRY` does not see. YAML allows far more than this reader."""
    first, *lines = section.split("\n")
    return not re.fullmatch(r"[a-z]+:", first) or any(
        line.strip() and not line.startswith("    ") and not _ENTRY.fullmatch(line) for line in lines
    )


def _entries(section: str) -> list[tuple[str, str]]:
    found = list(_ENTRY.finditer(section))
    ends = [item.start() for item in found[1:]] + [len(section)]
    return [(item[1], section[item.end() : end]) for item, end in zip(found, ends, strict=True)]


def read_lock(path: str, raw: bytes) -> tuple[list[Wanted], list[DependencyFinding]]:
    """What a lock file asks for. A file that cannot be read completely gives a finding, never a shorter list."""
    reader, name = _Reader(path), posixpath.basename(path)
    readers: dict[str, Any] = dict(zip(LOCKS, (reader.uv, reader.npm, reader.pnpm, reader.cargo), strict=True))
    if name not in readers or len(raw) > MAX_LOCK:
        reader.note("lock_unsupported", "This is no lock file of a known kind and size.")
        return [], reader.findings
    try:
        readers[name](raw.decode("utf-8"))
    except (ValueError, KeyError, TypeError, AttributeError, ContractError, RecursionError):
        reader.note("lock_unreadable", "The file does not have the documented form.")
    if not reader.packages and not reader.findings and not reader.local:
        reader.note("lock_unreadable", "The file names no package.")
    return reader.packages, reader.findings


def check_locks(
    locks: dict[str, bytes], image: Iterable[LockedPackage], omitted: Iterable[str] = ()
) -> tuple[DependencyFinding, ...]:
    """Reasons why an image does not hold what the locks ask for. Empty means that every package matches.

    `omitted` names packages that the image leaves out on purpose, which its reviewer has seen.
    """
    held = {(item.ecosystem, item.package): item.integrity for item in image}
    left_out = set(omitted)
    wanted: dict[tuple[Ecosystem, str], Wanted] = {}
    findings = [] if locks else [DependencyFinding("lock_missing", "No lock file was given.")]
    for path, raw in sorted(locks.items()):
        packages, problems = read_lock(path, raw)
        findings += problems
        for item in packages:
            key = (item.ecosystem, item.package)
            earlier = wanted.setdefault(key, item)
            if earlier.integrities != item.integrities:
                findings.append(DependencyFinding("integrity_differs", f"{path}: {item.package} is locked twice."))
            if key not in held:
                if not item.optional and item.package not in left_out:
                    findings.append(DependencyFinding("package_missing", f"The image lacks {item.package}."))
            elif held[key] not in item.integrities:
                findings.append(DependencyFinding("integrity_differs", f"{path}: {item.package} has other bytes."))
    for ecosystem, package in sorted(held.keys() - wanted.keys()):
        findings.append(DependencyFinding("package_not_locked", f"No lock names {package} ({ecosystem})."))
    return tuple(dict.fromkeys(findings))


def sbom_packages(raw: bytes) -> set[tuple[str, str]] | None:
    """Ecosystem and name@version of each component in a CycloneDX JSON document. None if one has no readable purl."""
    found = set()
    try:
        body = json.loads(raw)
        if body["bomFormat"] != "CycloneDX":
            return None
        for component in body["components"]:
            match = re.fullmatch(r"pkg:(pypi|npm|cargo)/(.+?)@([^@?#]+)", component["purl"])
            if match is None:
                return None
            found.add((match[1], f"{match[2].replace('%40', '@')}@{match[3]}"))
    except (ValueError, KeyError, TypeError):
        return None
    return found
