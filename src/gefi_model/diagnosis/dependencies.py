"""Which resolved package versions differ between two commits, and which of them the failing test can load.

Read from the lock files, never installed or run. A changed version is a hypothesis: many changes arrive together, and
only a replay with the earlier lock file can tell. A lock file that this module cannot read is named, not skipped.
"""

from __future__ import annotations

import json
import posixpath
import re
import tomllib
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.manifests import package_of, python_name
from gefi_model.adapters.repo.query import Index

MAX_LOCK = 16 * 1024 * 1024
_NUMBER = re.compile(r"\d+")


@dataclass(frozen=True)
class PackageChange:
    lock: str
    ecosystem: str
    name: str
    before: tuple[str, ...]
    after: tuple[str, ...]
    kind: str
    """`added`, `removed`, `major`, `minor`, `patch`, `other`; `downgrade:` in front when the version went down."""


def _npm_lock(text: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for key, row in (json.loads(text).get("packages") or {}).items():
        if "node_modules/" in key and row.get("version"):
            out[key.rsplit("node_modules/", 1)[1]].add(str(row["version"]))
    return out


def _pnpm_lock(text: str) -> dict[str, set[str]]:
    """Keys below `packages:`, such as `'@scope/name@1.2.3':`. The file has a fixed layout, so lines are enough."""
    out: dict[str, set[str]] = defaultdict(set)
    inside = found = False
    for line in text.split("\n"):
        if re.match(r"\S", line):
            inside = line.rstrip() == "packages:"
            found |= inside
        elif inside and (m := re.match(r"  '?/?((?:@[^/'@]+/)?[^@/'()]+)@([^'():]+)[^:]*'?:", line)):
            out[m[1]].add(m[2])
    if not found:
        raise ValueError("no packages section")
    return out


def _toml_lock(text: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for row in tomllib.loads(text)["package"]:
        out[str(row["name"])].add(str(row.get("version", "")))
    return out


def _pins(text: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for m in re.finditer(r"(?m)^\s*([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;\\#]+)", text):
        out[python_name(m[1])].add(m[2])
    return out


_READERS: dict[str, tuple[str, Callable[[str], dict[str, set[str]]]]] = {
    "package-lock.json": ("npm", _npm_lock), "pnpm-lock.yaml": ("npm", _pnpm_lock),
    "Cargo.lock": ("cargo", _toml_lock), "uv.lock": ("python", _toml_lock),
}  # fmt: skip


def reader(path: str) -> tuple[str, Callable[[str], dict[str, set[str]]]] | None:
    name = posixpath.basename(path)
    if re.fullmatch(r"requirements[\w.-]*\.(txt|lock)", name):
        return "python", _pins
    return _READERS.get(name)


def _step(before: set[str], after: set[str]) -> str:
    if not before:
        return "added"
    if not after:
        return "removed"
    old, new = (max(([int(n) for n in _NUMBER.findall(v.split("+")[0])], v) for v in s) for s in (before, after))
    down = "downgrade:" if new[0] < old[0] else ""
    for name, a, b in zip(("major", "minor", "patch"), old[0], new[0], strict=False):
        if a != b:
            # Below 1.0 a minor step may break, so it is called what it can do.
            return down + ("major" if name == "minor" and old[0][0] == new[0][0] == 0 else name)
    return "other"


def package_changes(git: Git, good: str, bad: str) -> tuple[list[PackageChange], list[str]]:
    """(differences of resolved versions, lock files that could not be read)"""
    out, unread = [], []
    for path, (_, before, after) in sorted(git.changes(good, bad).items()):
        found = reader(path)
        if found is None:
            continue
        ecosystem, read = found
        blobs = git.blobs([b for b in (before, after) if b])
        try:
            if any(len(data) > MAX_LOCK for data in blobs.values()):
                raise ValueError("too large")
            old, new = (read(blobs[b].decode("utf-8")) if b else {} for b in (before, after))
        except (ValueError, KeyError, TypeError, AttributeError):  # TOML, JSON and UTF-8 errors are ValueErrors
            unread.append(path)
            continue
        for name in sorted(old.keys() | new.keys()):
            a, b = old.get(name, set()), new.get(name, set())
            if a != b:
                out.append(PackageChange(path, ecosystem, name, tuple(sorted(a)), tuple(sorted(b)), _step(a, b)))
    return out, unread


def loaded_packages(index: Index, files: Collection[str]) -> dict[tuple[str, str], list[str]]:
    """{(ecosystem, package): files} for packages that these files import by name.

    A Python import may have another name than its package (`yaml` is PyYAML). Such a package is not found here.
    """
    out: dict[tuple[str, str], list[str]] = defaultdict(list)
    for path in sorted(files):
        ecosystem = "python" if path.endswith(".py") else "cargo" if path.endswith(".rs") else "npm"
        for (target,) in index.db.execute(
            "SELECT DISTINCT target FROM edges WHERE src=? AND status='external' AND kind!='call'", (path,)
        ):
            if name := package_of(ecosystem, str(target)):
                out[ecosystem, _same(ecosystem, name)].append(path)
    return out


def _same(ecosystem: str, name: str) -> str:
    """One spelling per package. Rust code writes `_` where the package may have `-`."""
    return python_name(name) if ecosystem == "python" else name.replace("-", "_") if ecosystem == "cargo" else name


def report(git: Git, good: str, bad: str, bad_index: Index, files: Collection[str]) -> dict[str, Any]:
    """Changed versions, those that the failing test loads first. `files` are the files that the test can load."""
    changes, unread = package_changes(git, good, bad)
    loaded = loaded_packages(bad_index, files)
    rows = []
    for c in changes:
        by = [p for p in loaded.get((c.ecosystem, _same(c.ecosystem, c.name)), []) if _covers(c.lock, p)]
        rows.append(
            {
                "lock": c.lock, "ecosystem": c.ecosystem, "package": c.name, "before": list(c.before),
                "after": list(c.after), "change": c.kind, "loaded_by": by[:20], "relation": "imported" if by else
                "not_known",
            }
        )  # fmt: skip
    order = {"major": 0, "removed": 1, "added": 2, "minor": 3, "other": 4, "patch": 5}
    rows.sort(key=lambda r: (not r["loaded_by"], order[str(r["change"]).removeprefix("downgrade:")], r["package"]))
    return {"changes": rows, "unread": unread, "basis": "lock_files", "cause": "not_established"}


def _covers(lock: str, path: str) -> bool:
    folder = posixpath.dirname(lock)
    return not folder or path.startswith(folder + "/")
