"""The search as it was before it became bounded: it visits every match. It says what the right answer is.

To go back to it, put this body into `DriveIndex.find`. It needs no change of the stored data.
"""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict

from gefi_model.adapters.drive.index import DriveIndex, Hit


def find(index: DriveIndex, query: str, limit: int = 10) -> list[Hit]:
    words = list(dict.fromkeys(re.findall(r"\w+", query.casefold())))[:32]
    rows = index.db.execute(
        "SELECT c.alias, c.chunk_id FROM chunk_text t JOIN chunks c ON c.id = t.rowid WHERE chunk_text MATCH ?"
        " ORDER BY t.rank, c.chunk_id, c.alias",
        (" OR ".join(f'"{word}"' for word in words),),
    ).fetchall()
    hits: dict[str, Hit] = {}
    also: dict[str, list[str]] = defaultdict(list)
    usable: dict[tuple[str, str], bool] = {}
    for row in rows:
        data = index._chunk(row["alias"], row["chunk_id"])
        source = (data["alias"], data["file_id"])
        if source not in usable:
            usable[source] = not index._chunk_problems(data)
        if not usable[source] or index._protected(data):
            continue
        if data["sha256"] in hits:
            also[data["sha256"]].append(f"{data['title']}: {data['section']}"[:500])
        elif len(hits) < limit:
            hits[data["sha256"]] = index._hit(data)
    return [dataclasses.replace(hit, also_at=tuple(also[key])) for key, hit in hits.items()]
