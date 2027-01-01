"""Measure imports of generated text: `uv run python tests/drive/benchmark_import.py 1000 10000`.

Every size runs in a process of its own, so that its memory peak is its own. All text is invented.
"""

from __future__ import annotations

import dataclasses
import json
import resource
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))

from drive_support import FOLDER_ID, NOTE, World
from knowledge_support import READ, right

PER_FILE = 100
WORDS = ("margin", "runway", "forecast", "ledger", "liquidity", "covenant", "invoice", "budget", "accrual", "variance")


def body(number: int, version: int = 0) -> bytes:
    parts = []
    for part in range(PER_FILE):
        text = " ".join(WORDS[(number * 7 + part * 3 + k * k) % len(WORDS)] for k in range(30))
        changed = f" edited{version}" if version and part == 0 else ""
        parts.append(f"# Part {part}\n\nfile{number} part{part} {text}{changed}.\n")
    return "\n".join(parts).encode()


class Meter:
    """Count what one step asks of Drive and of the index, and how long the longest write lock was held."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.path = world.index.path
        self.parsed = 0
        parser = world.index._parser

        def parse(raw: bytes, media_type: str) -> Any:
            self.parsed += 1
            return parser(raw, media_type)

        world.index._parser = parse

    def step(self, action: Any) -> dict[str, Any]:
        db, calls = self.world.index.db, len(self.world.drive.calls)
        research = self.world.research.db
        research_rows = research.total_changes
        parsed = self.parsed
        rows, locks, journal, since = db.total_changes, [0.0], [0], [0.0]
        beside = self.path.with_name(self.path.name + "-journal") if self.path else None

        def watch(statement: str) -> None:
            if statement.startswith("BEGIN IMMEDIATE"):
                since[0] = time.perf_counter()
            elif statement == "COMMIT":
                locks.append(time.perf_counter() - since[0])
                if beside and beside.exists():
                    journal.append(beside.stat().st_size)

        db.set_trace_callback(watch)
        start = time.perf_counter()
        action()
        seconds = time.perf_counter() - start
        db.set_trace_callback(None)
        return {
            "seconds": round(seconds, 3),
            "longest_lock_ms": round(max(locks) * 1000, 1),
            "rows_changed": db.total_changes - rows,
            "research_rows_changed": research.total_changes - research_rows,
            "journal_kb": max(journal) // 1024,
            "drive": dict(Counter(kind for kind, _ in self.world.drive.calls[calls:])),
            "peak_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
            "parsed_files": self.parsed - parsed,
            "database_kib": sum(
                path.stat().st_size for path in (self.path, self.world.research.path) if path is not None
            )
            // 1024,
        }


def measure(chunks: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        world = World(Path(folder))
        del world.drive.files[NOTE]
        names = [world.add(f"file-{n:06d}", f"Note {n}", body(n)) for n in range(chunks // PER_FILE)]
        grant(world, names, "rev-1")
        meter = Meter(world)
        out: dict[str, Any] = {"integration": "mock", "chunks": chunks, "first_import": meter.step(world.sync)}
        out["nothing_changed"] = meter.step(world.sync)
        world.change(names[1], body(1, 1))
        grant(world, names[1:2], "rev-2")
        out["one_file_edited"] = meter.step(world.sync)
        world.research.revoke(f"source:{names[2]}", actor="rights-officer", reason="withdrawn")
        out["one_file_revoked"] = meter.step(world.sync)
        root = world.drive.files[FOLDER_ID]
        world.drive.files[FOLDER_ID] = dataclasses.replace(root, name="Another name")
        out["folder_renamed"] = meter.step(world.sync)
        world.scope = dataclasses.replace(world.scope, excluded=frozenset(names[3:4]))
        out["one_file_excluded"] = meter.step(world.sync)
        return out


def grant(world: World, names: list[str], revision: str) -> None:
    """What a first look at the metadata and a rights officer do before an import, in one transaction."""
    from gefi_model.knowledge.contracts import SourceRevision

    with world.research.transaction():
        for name in names:
            world.research.register_source(
                SourceRevision(
                    source_id=name,
                    system="drive",
                    alias=name,
                    revision=revision,
                    content_sha256=None,
                    observed_at=world.clock.now,
                    fresh_until="2026-01-11T00:00:00Z",
                    registered_by="importer",
                )
            )
            for kind in READ:
                world.research.decide_right(right(kind, name, revision))


if __name__ == "__main__":
    if sys.argv[1] == "--one":
        sys.stdout.write(json.dumps(measure(int(sys.argv[2]))) + "\n")
    else:
        for size in sys.argv[1:]:
            subprocess.run([sys.executable, __file__, "--one", size], check=True)
