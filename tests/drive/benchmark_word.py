"""Synthetic structured Word ingestion and revision replay. Uses the same inputs on either implementation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from drive.benchmark_import import Meter, grant
from drive.test_parsers import para, word, word_row
from drive_support import NOTE, World

from gefi_model.adapters.drive.source import DOCX

FILES = 10


def document(rows: int, file: int, version: int = 0) -> bytes:
    header = word_row(para("Observation date"), para("Cash (USD)"), para("Available funding (USD)"), header=True)
    observed = [
        word_row(para(f"Cashline{file}row{row}"), para(f"{1000 + row + version}.00"), para("12000.00"))
        for row in range(rows)
    ]
    return word(para("Synthetic cash schedule") + "<w:tbl>" + header + "".join(observed) + "</w:tbl>")


def measure(size: int) -> dict[str, Any]:
    with TemporaryDirectory() as folder:
        world = World(Path(folder))
        del world.drive.files[NOTE]
        names = [
            world.add(f"docx-{file:03d}", f"Synthetic note {file}", document(size // FILES, file), media_type=DOCX)
            for file in range(FILES)
        ]
        grant(world, names, "rev-1")
        meter = Meter(world)
        first = meter.step(world.sync)
        unchanged = meter.step(world.sync)
        manifest = world.index.manifest(world.scope.alias)
        cases = [(file, row) for file in range(FILES) for row in (0, size // FILES - 1)]
        start = perf_counter()
        found = [world.index.find(f"Cashline{file}row{row}", limit=1) for file, row in cases]
        search_ms = 1000 * (perf_counter() - start)
        hits = [hits[0] for hits in found if hits]
        assert hits == [world.index.trace(hit.chunk_id) for hit in hits]
        context = sum("Column B (Cash (USD))" in hit.source.content.decode() for hit in hits)
        world.change(names[0], document(size // FILES, 0, version=1))
        grant(world, [names[0]], "rev-2")
        changed = meter.step(world.sync)
        [recent] = world.index.find("Cashline0row0", limit=1)
        assert hits[0].source_node != recent.source_node
        world.index.close()
        world.research.close()
    return {
        "integration": "mock",
        "input_rows": size,
        "published_chunks": sum(item.chunks for item in manifest.items),
        "search_probes": len(cases),
        "search_hits": len(hits),
        "hits_with_cash_column_label": context,
        "search_ms": round(search_ms, 2),
        "initial": first,
        "unchanged": unchanged,
        "revised": changed,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=int, nargs="+", choices=[100, 1000, 10000])
    args = parser.parse_args()
    for size in args.rows:
        print(json.dumps(measure(size)))
