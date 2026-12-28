"""A second process that reads or builds the index and stops where it is told, so that every overlap is repeatable."""

from __future__ import annotations

import multiprocessing
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from repo.upstream_double import DoubleBridge

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.store import Store
from gefi_model.errors import GefiModelError

LIMIT = 60


class Stopping(Store):
    """Says at which step it is, and waits there for `go`."""

    line: Connection
    stops: frozenset[str] = frozenset()

    def _at(self, step: str) -> None:
        if step in self.stops:
            self.stops -= {step}
            self.line.send(("at", step))
            self.line.recv()


def content(db: Any) -> dict[str, str]:
    return dict(db.execute("SELECT path, blob FROM files"))


def _work(line: Connection, root: Path, repo: Path, options: dict[str, Any]) -> None:
    git, store = Git(repo), Stopping(root, **options)
    store.line = line
    while (order := line.recv()) is not None:
        what, commit, stops = order
        store.stops = frozenset(stops)
        try:
            if what == "build":
                made = store.build(git, DoubleBridge(), commit, use_members=False)  # type: ignore[arg-type]
                line.send(("done", (made["generation"], made["in_use"])))
            else:
                db, receipt = store.open(commit)
                store._at("open")
                line.send(("done", (receipt["commit"], content(db))))
                db.close()
        except GefiModelError as error:
            line.send(("refused", error.code))


class Worker:
    def __init__(self, root: Path, repo: Path, **options: Any) -> None:
        context = multiprocessing.get_context("spawn")
        self.line, theirs = context.Pipe()
        self.process = context.Process(target=_work, args=(theirs, root, repo, options), daemon=True)
        self.process.start()
        theirs.close()

    def start(self, what: str, commit: str | None = None, *stops: str) -> None:
        self.line.send((what, commit, stops))

    def answer(self) -> tuple[str, Any]:
        assert self.line.poll(LIMIT), "the other process says nothing"
        found: tuple[str, Any] = self.line.recv()
        return found

    def go(self) -> None:
        self.line.send("go")

    def end(self) -> None:
        self.process.kill()
        self.process.join(LIMIT)
        self.line.close()
