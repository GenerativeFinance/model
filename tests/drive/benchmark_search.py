"""Compare the bounded search with the one that visits every match, on generated text.

`uv run python tests/drive/benchmark_search.py 1000 10000 100000`. Every measurement of memory has its own process.
"""

from __future__ import annotations

import json
import resource
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))

from drive import search_reference
from drive.benchmark_import import PER_FILE, body, grant
from drive_support import NOTE, World

QUERIES = {"broad": "margin runway forecast", "one file": "file7", "one part of every file": "part5"}


def build(folder: Path, chunks: int) -> None:
    world = World(folder)
    del world.drive.files[NOTE]
    names = [world.add(f"file-{n:06d}", f"Note {n}", body(n)) for n in range(chunks // PER_FILE)]
    grant(world, names, "rev-1")
    world.sync()


def measure(folder: Path, which: str) -> dict[str, Any]:
    world = World(folder)
    index = world.index
    find = index.find if which == "bounded" else lambda query, limit: search_reference.find(index, query, limit)
    base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out: dict[str, Any] = {"search": which}

    def one(name: str, query: str) -> None:
        start = time.perf_counter()
        hits = find(query, 10)
        cold = time.perf_counter() - start
        warm = []
        for _ in range(10 if cold < 2 else 2):
            start = time.perf_counter()
            find(query, 10)
            warm.append(time.perf_counter() - start)
        statements = {"index_statements": 0, "chunk_reads": 0, "research_statements": 0}

        def count(statement: str) -> None:
            statements["index_statements"] += not statement.startswith("--")  # Exclude internal FTS statements.
            statements["chunk_reads"] += statement.startswith("SELECT c.*, d.revision")

        def count_research(_: str) -> None:
            statements["research_statements"] += 1

        index.db.set_trace_callback(count)
        world.research.db.set_trace_callback(count_research)
        tracemalloc.start()
        find(query, 10)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        index.db.set_trace_callback(None)
        world.research.db.set_trace_callback(None)
        warm.sort()
        out[name] = {
            "hits": len(hits),
            "cold_ms": round(cold * 1000, 1),
            "warm_p50_ms": round(statistics.median(warm) * 1000, 1),
            "runs": len(warm),
            "warm_p95_ms": round(warm[int(len(warm) * 0.95)] * 1000, 1),
            **statements,
            "python_peak_kb": peak // 1024,
        }

    for name, query in QUERIES.items():
        one(name, query)
    with world.research.transaction():
        for (name,) in index.db.execute("SELECT file_id FROM documents").fetchall():
            world.research.mark_unavailable(name, actor="importer")
    one("broad, all denied", QUERIES["broad"])
    out["resident_growth_mb"] = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - base) // 1024
    return out


if __name__ == "__main__":
    if sys.argv[1] == "--build":
        build(Path(sys.argv[3]), int(sys.argv[2]))
    elif sys.argv[1] == "--measure":
        sys.stdout.write(json.dumps(measure(Path(sys.argv[3]), sys.argv[2])) + "\n")
    else:
        for size in sys.argv[1:]:
            for which in ("bounded", "every match"):
                with tempfile.TemporaryDirectory() as folder:
                    subprocess.run([sys.executable, __file__, "--build", size, folder], check=True)
                    sys.stdout.write(f"{size} ")
                    sys.stdout.flush()
                    subprocess.run([sys.executable, __file__, "--measure", which, folder], check=True)
