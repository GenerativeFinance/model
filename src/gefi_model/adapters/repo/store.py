"""Generations of the index: built aside, checked, published in one rename, and kept while somebody reads them.

    <root>/generations/<commit>-<digest>/index.sqlite, upstream.json, receipt.json
    <root>/CATALOGUE.json   the published generation, the earlier ones that are kept, and the digest of each receipt
    <root>/lock             held by the one writer

The catalogue is the only pointer. It is replaced in one rename, so a crash leaves the old state or the new one, and
nothing in between can be read. A reader holds a shared lock on the folder of its generation from before the check until
its connection is closed. The writer removes a folder only under an exclusive lock, so it never takes one away from a
reader. Both locks end with the process, also after a crash.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from glob import escape
from pathlib import Path
from typing import Any

from gefi_model.adapters.repo import members
from gefi_model.adapters.repo.build import PYTHON_ROOTS, VERSION, Builder, rules
from gefi_model.adapters.repo.files import is_sealed, pretty, seal, sync_folder, write_atomic
from gefi_model.adapters.repo.git import SHA, Git
from gefi_model.adapters.repo.overlay import withheld
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.errors import ContractError, GefiModelError

FORMAT = "gefi-model-index-catalogue/1"
CATALOGUE = "CATALOGUE.json"
OLD_POINTERS = ("CURRENT", "HISTORY")
FILES = ("index.sqlite", "upstream.json")
NAME = re.compile(r"[0-9a-f]{40}-[0-9a-f]{16}")
DIGEST = re.compile(r"[0-9a-f]{64}")
STEPS = (
    "locked", "swept", "indexed", "written", "receipt", "placed", "published", "old_pointers_removed", "pruned",
)  # fmt: skip
"""The points of a build at which a test stops it. Before `published` the old state holds, from there on the new one."""
TRIES, PAUSE = 40, 0.01


class IndexStoreError(GefiModelError):
    """The requested generation is absent, damaged, stale or being written by another process."""


class Lease:
    """A lock on the folder of one generation, for as long as the descriptor is open."""

    def __init__(self, descriptor: int) -> None:
        self._descriptor: int | None = descriptor

    @property
    def descriptor(self) -> int:
        if self._descriptor is None:
            raise IndexStoreError("index_lease_ended", "the generation was given back")
        return self._descriptor

    def close(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None

    def __enter__(self) -> Lease:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


class Snapshot(sqlite3.Connection):
    """A read-only connection that keeps its generation from being removed until it is closed.

    Close it. Python's own statement cache otherwise holds it until the next garbage collection.
    """

    lease: Lease | None = None

    def close(self) -> None:
        super().close()
        if self.lease is not None:
            self.lease.close()


@dataclass(frozen=True)
class Catalogue:
    """`kept` is in the order of publication and holds `current`. A receipt is None if an older format named it."""

    current: str | None = None
    kept: tuple[tuple[str, str | None], ...] = ()
    sequence: int = 0

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.kept]

    def with_current(self, name: str, receipt: str, keep: int) -> Catalogue:
        kept = (*(row for row in self.kept if row[0] != name), (name, receipt))
        return Catalogue(name, kept[-keep:], self.sequence + 1)

    def back_to(self, name: str) -> Catalogue:
        return replace(
            self, current=name, kept=self.kept[: self.names.index(name) + 1], sequence=self.sequence + 1
        )  # fmt: skip


def _sha256(path: str | Path, folder: int | None = None) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder), "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class Store:
    def __init__(self, root: Path, keep: int = 3, wait: float = 0.0) -> None:
        """`keep` generations stay for rollback. `wait` is how long a writer waits for another one, in seconds."""
        if keep < 1:
            raise IndexStoreError("index_keep_invalid", str(keep))
        self.root, self.keep, self.wait = root.resolve(), keep, wait
        self.generations = self.root / "generations"

    def _at(self, step: str) -> None:
        """Does nothing. Tests stop a build here."""

    # -- reading ---------------------------------------------------------------------------------------------------

    def catalogue(self) -> Catalogue:
        """What is published. A damaged catalogue is refused, never guessed."""
        try:
            data = json.loads((self.root / CATALOGUE).read_bytes())
        except FileNotFoundError:
            return self._old_pointers()
        except OSError as error:
            raise IndexStoreError("index_unreadable", CATALOGUE) from error
        except (ValueError, RecursionError) as error:
            raise IndexStoreError("index_corrupt", CATALOGUE) from error
        try:
            found = Catalogue(
                data["current"], tuple((row["name"], row["receipt"]) for row in data["kept"]), data["sequence"]
            )
            names = found.names
            sound = (
                is_sealed(data)
                and data["format"] == FORMAT
                and type(found.sequence) is int
                and found.sequence >= 0
                and all(NAME.fullmatch(name) for name in names)
                and all(receipt is None or DIGEST.fullmatch(receipt) for _, receipt in found.kept)
                and len(set(names)) == len(names)
                and found.current in names
            )
        except (KeyError, TypeError, ContractError) as error:
            raise IndexStoreError("index_corrupt", CATALOGUE) from error
        if not sound:
            raise IndexStoreError("index_corrupt", CATALOGUE)
        return found

    def _old_pointers(self) -> Catalogue:
        """The two files of the older format. What stands after CURRENT was never published."""
        try:
            current, history = (
                (self.root / name).read_text().split() if (self.root / name).is_file() else [] for name in OLD_POINTERS
            )
        except (OSError, UnicodeDecodeError) as error:
            raise IndexStoreError("index_unreadable", "CURRENT or HISTORY") from error
        if not current:
            return Catalogue()
        name = current[0]
        names = history[: history.index(name) + 1] if name in history else [name]
        if not all(NAME.fullmatch(n) for n in names) or len(set(names)) != len(names):
            raise IndexStoreError("index_corrupt", "CURRENT or HISTORY")
        return Catalogue(name, tuple((n, None) for n in names))

    def history(self) -> list[str]:
        return self.catalogue().names

    def current(self) -> str | None:
        return self.catalogue().current

    def _lease(self, name: str, how: int = fcntl.LOCK_SH) -> Lease | None:
        """The folder of a generation, locked. None if it is gone, being removed, or in use when `how` is exclusive."""
        folder = self.generations / name
        try:
            lease = Lease(os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC))
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                return None
            raise IndexStoreError("index_unreadable", name) from error
        try:
            fcntl.flock(lease.descriptor, how | fcntl.LOCK_NB)
            mine, there = os.fstat(lease.descriptor), os.stat(folder, follow_symlinks=False)
        except (BlockingIOError, FileNotFoundError):
            lease.close()
            return None
        except OSError as error:
            lease.close()
            raise IndexStoreError("index_unreadable", name) from error
        if (mine.st_dev, mine.st_ino) != (there.st_dev, there.st_ino):  # Removed and made anew in between.
            lease.close()
            return None
        return lease

    @staticmethod
    def _read_receipt(lease: Lease, name: str) -> dict[str, Any]:
        """Check that the receipt identifies this directory and describes the expected files."""
        try:
            with os.fdopen(
                os.open("receipt.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=lease.descriptor), "rb"
            ) as handle:
                receipt: dict[str, Any] = json.loads(handle.read())
        except OSError as error:
            raise IndexStoreError("index_generation_missing", f"{name}: receipt") from error
        except (ValueError, RecursionError) as error:
            raise IndexStoreError("index_corrupt", f"{name}: receipt") from error
        try:
            logical = receipt["logical_digest"]
            identifier = receipt["digest"] if "publication" in receipt else logical
            sound = (
                is_sealed(receipt)
                and SHA.fullmatch(receipt["commit"])
                and DIGEST.fullmatch(logical)
                and f"{receipt['commit']}-{identifier[:16]}" == name
                and isinstance(receipt["version"], str)
                and isinstance(receipt["files"], dict)
                and set(receipt["files"]) == set(FILES)
                and all(DIGEST.fullmatch(value) for value in receipt["files"].values())
            )
        except (KeyError, TypeError, ContractError):
            sound = False
        if not sound:
            raise IndexStoreError("index_corrupt", f"{name}: receipt")
        return receipt

    @staticmethod
    def _checked(lease: Lease, name: str, expected: str | None = None) -> dict[str, Any]:
        """The receipt, after a comparison of every file with it and, if given, of itself with the catalogue."""
        receipt = Store._read_receipt(lease, name)
        if expected is not None and receipt["digest"] != expected:
            raise IndexStoreError("index_corrupt", f"{name}: not the receipt that was published")
        for file, digest in receipt["files"].items():
            try:
                same = _sha256(file, lease.descriptor) == digest
            except OSError:
                same = False
            if not same:
                raise IndexStoreError("index_corrupt", f"{name}: {file}")
        return receipt

    def receipt(self, name: str, expected: str | None = None) -> dict[str, Any]:
        """The checked receipt of a generation. Any byte that differs from it is refused."""
        lease = self._lease(name) if NAME.fullmatch(name) else None
        if lease is None:
            raise IndexStoreError("index_generation_missing", name[:80])
        with lease:
            return self._checked(lease, name, expected)

    @staticmethod
    def _wanted(state: Catalogue, commit: str | None) -> tuple[str, str | None]:
        if state.current is None:
            raise IndexStoreError("index_missing", "run `gefi-model index build`")
        rows = dict(state.kept)
        if commit is None or state.current.startswith(commit + "-"):
            return state.current, rows[state.current]
        name = next((n for n in reversed(state.names) if n.startswith(commit + "-")), None)
        if name is None:
            raise IndexStoreError("index_stale", f"published {state.current[:40]}, wanted {commit}")
        return name, rows[name]

    def open(self, commit: str | None = None) -> tuple[Snapshot, dict[str, Any]]:
        """The published index. With `commit`, an index of any other commit is refused as stale.

        The answer is one whole generation, and it stays readable until the connection is closed, whatever is published
        meanwhile. If a build removes a generation between the look at the catalogue and the lock, it looks again.
        """
        for turn in range(TRIES):
            name, expected = self._wanted(self.catalogue(), commit)
            self._at("chosen")
            if (lease := self._lease(name)) is not None:
                break
            time.sleep(PAUSE if turn else 0)
        else:
            code = "index_busy" if (self.generations / name).is_dir() else "index_generation_missing"
            raise IndexStoreError(code, name)
        try:
            receipt = self._checked(lease, name, expected)
            if receipt["version"] != VERSION:
                raise IndexStoreError("index_version", f"{receipt['version']}, this code reads {VERSION}")
            self._at("checked")
            return self._connect(lease, name, receipt), receipt
        except BaseException:
            lease.close()
            raise

    def _connect(self, lease: Lease, name: str, receipt: dict[str, Any]) -> Snapshot:
        uri = (self.generations / name / "index.sqlite").as_uri() + "?mode=ro&immutable=1"
        db = None
        try:
            db = sqlite3.connect(uri, uri=True, factory=Snapshot)
            meta = dict(db.execute("SELECT key, value FROM meta WHERE key IN ('commit', 'digest', 'version')"))
        except sqlite3.Error as error:
            if db is not None:
                db.close()
            raise IndexStoreError("index_corrupt", f"{name}: index.sqlite") from error
        if meta != {"commit": receipt["commit"], "digest": receipt["logical_digest"], "version": receipt["version"]}:
            db.close()
            raise IndexStoreError("index_corrupt", f"{name}: the database is of another generation")
        db.lease = lease
        return db

    def usage(self) -> list[dict[str, Any]]:
        """Every generation on disk: its size, whether it is in the catalogue, and whether somebody reads it."""
        kept, out = set(self.history()), []
        for name in self._folders():
            free = self._lease(name, fcntl.LOCK_EX)
            if free is not None:
                free.close()
            try:
                size = sum(f.stat().st_size for f in (self.generations / name).iterdir())
            except FileNotFoundError:
                continue
            out.append({"name": name, "bytes": size, "kept": name in kept, "in_use": free is None})
        return out

    # -- writing ---------------------------------------------------------------------------------------------------

    @contextmanager
    def _writer(self) -> Iterator[None]:
        """The only writer. A full disk or a refused write ends as one stable refusal, and what was published stays."""
        until = time.monotonic() + self.wait
        try:
            self.generations.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (self.root / "lock").open("a") as handle:
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as error:
                        if time.monotonic() >= until:
                            raise IndexStoreError("index_busy", str(self.root)) from error
                        time.sleep(0.05)
                self._at("locked")
                yield
        except (OSError, sqlite3.Error) as error:
            raise IndexStoreError("index_write_failed", f"{type(error).__name__}: {error}"[:200]) from error

    def build(
        self, git: Git, bridge: Bridge, commit: str, *, incremental: bool = True, use_members: bool = True
    ) -> dict[str, Any]:
        """Build and publish `commit`.

        What did not change since the published generation is taken from it, after its bytes were checked. The graph of
        the commit is always made anew. If exactly this commit was built with the same rules, nothing is done.
        """
        commit = git.commit(commit)
        with self._writer():
            began = time.monotonic()
            state, sound = self._state()
            self._sweep()
            self._at("swept")
            source, before = None, None
            made_by = {"rules": rules(members.load()[1] if use_members else "off"), "upstream": bridge.identity}
            if incremental and state.current and (known := self._source(state)):
                source = state.current
                prior_rules = known.get("made_by")
                if known["version"] == VERSION and prior_rules == made_by and known["commit"] == commit:
                    return self._unchanged(state, known, source, began)
                if prior_rules == made_by:
                    before = self.generations / source / "upstream.json"
            tree = git.ls_tree(commit)
            roots = [r for r in PYTHON_ROOTS if any(p.startswith(r + "/") for p in tree)]
            excluded = [escape(path) for path in sorted(tree) if withheld(path)]
            answer = bridge.call(
                "index",
                {
                    "repo": str(Path(git.repo).resolve()), "commit": commit, "include": [""], "python_roots": roots,
                    "exclude": excluded, "previous": str(before) if before else None,
                },
            )  # fmt: skip
            self._at("indexed")
            work = Path(tempfile.mkdtemp(prefix=".work-", dir=self.generations))
            try:
                base = self.generations / source / "index.sqlite" if source else None
                builder = Builder(git, commit, answer, work / "index.sqlite", use_members, base)
                logical = builder.build()
                (work / "upstream.json").write_text(json.dumps(answer["index"]))
                self._check(work / "index.sqlite")
                self._at("written")
                name = f"{commit}-{logical[:16]}"
                receipt = seal(
                    {
                        "version": VERSION,
                        "commit": commit,
                        "logical_digest": logical,
                        "upstream": answer["upstream"],
                        "class_members": members.load()[1] if use_members else "off",
                        "built_from": source,
                        "made_by": made_by,
                        "records_total": len(answer["index"]["files"]),
                        "files": {f: _synced_sha256(work / f) for f in FILES},
                    }
                )
                write_atomic(work / "receipt.json", pretty(receipt))
                self._at("receipt")
                name, receipt = self._place(work, name, receipt, state)
                self._at("placed")
                publishing = time.monotonic()
                self._publish(state.with_current(name, receipt["digest"], self.keep))
                published = time.monotonic()
            finally:
                shutil.rmtree(work, ignore_errors=True)
            reused = self._reused(before, answer["index"])
            in_use = self._prune() if sound else []
            self._at("pruned")
            seconds = {"locked": time.monotonic() - began, "publishing": published - publishing}
        return {
            **receipt, "generation": name, "records": reused, "work": builder.work, "in_use": in_use,
            "catalogue": "ok" if sound else "damaged_and_replaced",
            "seconds": {k: round(v, 4) for k, v in seconds.items()},
        }  # fmt: skip

    def _unchanged(self, state: Catalogue, receipt: dict[str, Any], name: str, began: float) -> dict[str, Any]:
        """The answer of a build that had nothing to do. A catalogue of the older format is still replaced."""
        if not (self.root / CATALOGUE).is_file():
            self._publish(state.with_current(name, receipt["digest"], self.keep))
        total = receipt.get("records_total")
        if type(total) is not int or total < 0:
            total = len(json.loads((self.generations / name / "upstream.json").read_bytes())["files"])
        in_use = self._prune()
        return {
            **receipt, "generation": name, "records": {"total": total, "unchanged": total},
            "work": {"reuse": "same_commit"}, "in_use": in_use, "catalogue": "ok",
            "seconds": {"locked": round(time.monotonic() - began, 4), "publishing": 0.0},
        }  # fmt: skip

    def _state(self) -> tuple[Catalogue, bool]:
        """(what is published, whether it could be read). A build may replace a damaged catalogue, a reader may not."""
        try:
            return self.catalogue(), True
        except IndexStoreError as error:
            if error.code != "index_corrupt":
                raise
            return Catalogue(), False

    def _source(self, state: Catalogue) -> dict[str, Any] | None:
        """Verify and return the source receipt once while the writer lock keeps the generation in place."""
        if state.current is None:
            return None
        try:
            return self.receipt(state.current, dict(state.kept)[state.current])
        except IndexStoreError:
            return None

    def _place(self, work: Path, name: str, receipt: dict[str, Any], state: Catalogue) -> tuple[str, dict[str, Any]]:
        """Reuse an identical generation or place the replacement under a fresh name before publication."""
        target = self.generations / name
        if os.path.lexists(target):
            try:
                found = self.receipt(name, dict(state.kept).get(name))
            except IndexStoreError:
                found = {}
            keys = ("logical_digest", "made_by", "version", "upstream")
            if all(found.get(key) == receipt[key] for key in keys):
                return name, found
            # The catalogue or a leased reader may still name the occupied directory.
            receipt = seal({**receipt, "publication": secrets.token_hex(16)})
            name = f"{receipt['commit']}-{receipt['digest'][:16]}"
            target = self.generations / name
            if os.path.lexists(target):
                raise IndexStoreError("index_generation_conflict", name)
            write_atomic(work / "receipt.json", pretty(receipt))
        os.rename(work, target)
        sync_folder(self.generations)
        return name, receipt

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

    def _publish(self, state: Catalogue) -> None:
        document = {
            "format": FORMAT, "sequence": state.sequence, "current": state.current,
            "kept": [{"name": name, "receipt": receipt} for name, receipt in state.kept],
        }  # fmt: skip
        write_atomic(self.root / CATALOGUE, pretty(seal(document)))
        self._at("published")
        for name in OLD_POINTERS:  # Older code then finds no index, instead of one that is out of date.
            (self.root / name).unlink(missing_ok=True)
        self._at("old_pointers_removed")

    def rollback(self, to: str | None = None) -> str:
        """Publish an earlier generation that still passes its checks, and drop the later ones from the catalogue.

        Without `to` it is the newest sound one before the present. With a commit it is that commit or a refusal, and to
        ask twice changes nothing.
        """
        with self._writer():
            state = self.catalogue()
            if to is not None:
                name, expected = self._wanted(state, to)
                self._usable(name, expected)
                if name != state.current:
                    self._publish(state.back_to(name))
                return name
            earlier = state.kept[: state.names.index(state.current)] if state.current else ()
            for name, expected in reversed(earlier):
                try:
                    self._usable(name, expected)
                except IndexStoreError:
                    continue
                self._publish(state.back_to(name))
                return name
            raise IndexStoreError("index_no_earlier_generation", state.current or "nothing published")

    def _usable(self, name: str, expected: str | None) -> None:
        lease = self._lease(name)
        if lease is None:
            raise IndexStoreError("index_generation_missing", name)
        with lease:
            receipt = self._checked(lease, name, expected)
            if receipt["version"] != VERSION:
                raise IndexStoreError("index_version", f"{receipt['version']}, this code reads {VERSION}")
            self._connect(lease, name, receipt).close()

    def _folders(self) -> list[str]:
        """The folders that this store made. Whatever else somebody put here is left alone."""
        if not self.generations.is_dir():
            return []
        return sorted(
            f.name for f in self.generations.iterdir() if NAME.fullmatch(f.name) and f.is_dir() and not f.is_symlink()
        )

    def _remove(self, name: str) -> bool:
        """Remove a generation, unless somebody reads it."""
        lease = self._lease(name, fcntl.LOCK_EX)
        if lease is None:
            return False
        with lease:
            try:
                self._read_receipt(lease, name)
            except IndexStoreError:
                return True  # Leave a directory whose ownership the store cannot establish.
            self._discard(name)
        return True

    def _discard(self, name: str) -> None:
        gone = self.generations / f".gone-{name}-{time.time_ns()}"
        os.rename(self.generations / name, gone)
        shutil.rmtree(gone, ignore_errors=True)

    def _sweep(self) -> None:
        """Remove what a stopped build left behind. Only the writer runs this."""
        for pattern in (".work-*", ".gone-*"):
            for folder in self.generations.glob(pattern):
                if not folder.is_symlink():
                    shutil.rmtree(folder, ignore_errors=True)

    def _prune(self) -> list[str]:
        """Remove what the catalogue no longer names. Returns those that stay because somebody reads them."""
        kept = set(self.history())
        return [name for name in self._folders() if name not in kept and not self._remove(name)]


def _synced_sha256(path: Path) -> str:
    """The digest of a file that is on the disk, and not only in memory, when this returns."""
    with path.open("rb") as handle:
        os.fsync(handle.fileno())
    return _sha256(path)
