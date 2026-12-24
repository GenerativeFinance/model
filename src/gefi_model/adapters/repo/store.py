"""Generations of the index: built aside, checked, published in one rename, and kept for rollback.

    <root>/generations/<commit>-<digest>/index.sqlite, upstream.json, receipt.json
    <root>/CURRENT      the published generation's name
    <root>/HISTORY      names in the order they were published

A crash leaves either the old CURRENT or the new one. Readers open a generation read-only and check its bytes against
the receipt, so a damaged file is refused. Readers never lock.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo import members
from gefi_model.adapters.repo.build import PYTHON_ROOTS, VERSION, Builder
from gefi_model.adapters.repo.files import is_sealed, pretty, seal, write_atomic
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.errors import GefiModelError


class IndexStoreError(GefiModelError):
    """The requested generation is absent, damaged, stale or being written by another process."""


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class Store:
    def __init__(self, root: Path, keep: int = 3) -> None:
        self.root, self.keep = root.resolve(), keep
        self.generations = self.root / "generations"

    @contextmanager
    def _writer(self) -> Iterator[None]:
        self.generations.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.root / "lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise IndexStoreError("index_busy", str(self.root)) from error
            yield

    def history(self) -> list[str]:
        file = self.root / "HISTORY"
        return file.read_text().split() if file.is_file() else []

    def current(self) -> str | None:
        file = self.root / "CURRENT"
        return file.read_text().strip() if file.is_file() else None

    def receipt(self, name: str) -> dict[str, Any]:
        """The checked receipt of a generation. Any byte that differs from it is refused."""
        folder = self.generations / name
        try:
            receipt: dict[str, Any] = json.loads((folder / "receipt.json").read_bytes())
        except (OSError, ValueError) as error:
            raise IndexStoreError("index_generation_missing", name) from error
        if not is_sealed(receipt) or f"{receipt['commit']}-{receipt['logical_digest'][:16]}" != name:
            raise IndexStoreError("index_corrupt", f"{name}: receipt")
        for file, expected in receipt["files"].items():
            path = folder / file
            if path.is_symlink() or not path.is_file() or _sha256(path) != expected:
                raise IndexStoreError("index_corrupt", f"{name}: {file}")
        return receipt

    def open(self, commit: str | None = None) -> tuple[sqlite3.Connection, dict[str, Any]]:
        """The published index. With `commit`, an index of any other commit is refused as stale."""
        name = self.current()
        if name is None:
            raise IndexStoreError("index_missing", "run `gefi-model index build`")
        if commit is not None and not name.startswith(commit + "-"):
            older = next((n for n in reversed(self.history()) if n.startswith(commit + "-")), None)
            if older is None or not (self.generations / older).is_dir():
                raise IndexStoreError("index_stale", f"published {name[:40]}, wanted {commit}")
            name = older
        receipt = self.receipt(name)
        if receipt["version"] != VERSION:
            raise IndexStoreError("index_version", f"{receipt['version']}, this code reads {VERSION}")
        uri = f"file:{self.generations / name / 'index.sqlite'}?mode=ro&immutable=1"
        return sqlite3.connect(uri, uri=True), receipt

    def build(
        self, git: Git, bridge: Bridge, commit: str, *, incremental: bool = True, use_members: bool = True
    ) -> dict[str, Any]:
        """Build and publish `commit`. Upstream records are reused by blob id; the graph is always rebuilt."""
        commit = git.commit(commit)
        with self._writer():
            self._sweep()
            previous, before = self.current(), None
            if incremental and previous:
                try:
                    self.receipt(previous)
                    before = self.generations / previous / "upstream.json"
                except IndexStoreError:
                    previous = None  # a damaged generation is never a source for the next one
            tree = git.ls_tree(commit)
            roots = [r for r in PYTHON_ROOTS if any(p.startswith(r + "/") for p in tree)]
            answer = bridge.call(
                "index",
                {
                    "repo": str(Path(git.repo).resolve()), "commit": commit, "include": [""], "python_roots": roots,
                    "previous": str(before) if before else None,
                },
            )  # fmt: skip
            work = Path(tempfile.mkdtemp(prefix=".work-", dir=self.generations))
            try:
                logical = Builder(git, commit, answer, work / "index.sqlite", use_members).build()
                (work / "upstream.json").write_text(json.dumps(answer["index"]))
                self._check(work / "index.sqlite")
                name = f"{commit}-{logical[:16]}"
                receipt = seal(
                    {
                        "version": VERSION,
                        "commit": commit,
                        "logical_digest": logical,
                        "upstream": answer["upstream"],
                        "class_members": members.load()[1] if use_members else "off",
                        "built_from": previous if before else None,
                        "files": {f: _sha256(work / f) for f in ("index.sqlite", "upstream.json")},
                    }
                )
                write_atomic(work / "receipt.json", pretty(receipt))
                target = self.generations / name
                if target.exists():
                    try:
                        self.receipt(name)
                    except IndexStoreError:
                        shutil.rmtree(target)
                if not target.exists():
                    os.rename(work, target)
                self._publish(name)
            finally:
                shutil.rmtree(work, ignore_errors=True)
            self._prune()
        reused = self._reused(before, answer["index"])
        return {**self.receipt(name), "generation": name, "records": reused}

    @staticmethod
    def _reused(before: Path | None, index: dict[str, Any]) -> dict[str, int]:
        """How many file records matched the previous generation by path, mode and blob."""
        rows = {(f["path"], f["mode"], f["blob"]) for f in index["files"]}
        if before is None or not before.is_file():
            return {"total": len(rows), "unchanged": 0}
        old = {(f["path"], f["mode"], f["blob"]) for f in json.loads(before.read_bytes())["files"]}
        return {"total": len(rows), "unchanged": len(rows & old)}

    @staticmethod
    def _check(path: Path) -> None:
        with sqlite3.connect(path) as db:
            result = db.execute("PRAGMA quick_check").fetchone()[0]
        db.close()
        if result != "ok":
            raise IndexStoreError("index_corrupt", str(result)[:200])

    def _publish(self, name: str) -> None:
        history = [n for n in self.history() if n != name] + [name]
        write_atomic(self.root / "HISTORY", ("\n".join(history) + "\n").encode())
        write_atomic(self.root / "CURRENT", (name + "\n").encode())

    def rollback(self) -> str:
        """Publish the newest earlier generation that still passes its checks, and drop the present one from history."""
        with self._writer():
            now, history = self.current(), self.history()
            earlier = history[: history.index(now)] if now in history else history
            for name in reversed(earlier):
                try:
                    self.receipt(name)
                except IndexStoreError:
                    continue
                write_atomic(self.root / "CURRENT", (name + "\n").encode())
                write_atomic(self.root / "HISTORY", ("\n".join(earlier[: earlier.index(name) + 1]) + "\n").encode())
                return name
            raise IndexStoreError("index_no_earlier_generation", now or "nothing published")

    def _sweep(self) -> None:
        """Remove what a crashed build left behind. Only the writer runs this."""
        for folder in self.generations.glob(".work-*"):
            shutil.rmtree(folder, ignore_errors=True)

    def _prune(self) -> None:
        kept = self.history()[-self.keep :]
        for folder in self.generations.iterdir():
            if folder.name not in kept and not folder.name.startswith("."):
                shutil.rmtree(folder, ignore_errors=True)
        write_atomic(self.root / "HISTORY", ("\n".join(kept) + "\n").encode())
