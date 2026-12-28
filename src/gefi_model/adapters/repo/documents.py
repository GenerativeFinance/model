"""Commands and API routes that current documents name and the code of the same commit does not have.

A lead, no proof: a document may describe a plan, another repository or a route that is built in a way the index does
not see. Dated records and files outside the canonical tree are left out, because they describe another time.
"""

from __future__ import annotations

import json
import re
from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import Index

_RUN = re.compile(
    r"\b(?:(?:npm|pnpm|yarn)(?: (?:-r|-w|--silent|--filter[= ]\S+|-F \S+|--dir[= ]\S+|-C \S+))* run) ([a-zA-Z][\w:.-]*)"
)
_ROUTE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\s+`?(/(?:v\d+|api|internal)/[^\s`'\"),;|]*)")
_DATED = re.compile(
    r"\d{4}-\d{2}-\d{2}|/(?:archive|evidence|history|reports?|reviews?|receipts?|audits?)/", re.IGNORECASE
)


def scripts(git: Git, commit: str) -> set[str]:
    """Script names of every package.json. One that cannot be read adds none, so the caller sees more leads."""
    wanted = {b for p, (_, b) in git.ls_tree(commit).items() if p.rpartition("/")[2] == "package.json"}
    out: set[str] = set()
    for data in git.blobs(wanted).values():
        try:
            out |= set(json.loads(data).get("scripts") or {})
        except (ValueError, AttributeError, TypeError):
            continue
    return out


def _shape(path: str) -> str:
    """`/v1/models/:id/x`, `/v1/models/{id}/x` and `/v1/models/<id>/x` have one shape."""
    path = path.split("?")[0].rstrip("/.:")
    return "/".join("*" if re.match(r"[:{<$[]", part) or part in ("*", "...") else part for part in path.split("/"))


def _matches(asked: str, known: set[str]) -> bool:
    if asked in known:
        return True
    # A document may write an example value where the route has a parameter.
    pattern = asked.split("/")
    return any(
        len(parts := k.split("/")) == len(pattern) and all(b in ("*", a) for a, b in zip(pattern, parts, strict=True))
        for k in known
    )


def statements(index: Index, links: Links | None = None) -> dict[str, Any]:
    links = links or Links(index)
    known = scripts(index.git, index.commit)
    served: dict[str, set[str]] = {}
    for r in [*index.routes(), *links.endpoints()]:
        if r["path"]:
            served.setdefault(str(r["method"]).upper(), set()).add(_shape(r["path"]))
    anywhere = served.get("ALL", set()) | served.get("USE", set())
    rows = index.db.execute(
        "SELECT path FROM files WHERE path LIKE '%.md' AND class='canonical' AND status='ok' ORDER BY path"
    ).fetchall()
    commands, routes, skipped = [], [], 0
    for (path,) in rows:
        if _DATED.search(path):
            skipped += 1
            continue
        for number, line in enumerate(index.data(path).decode("utf-8", "replace").split("\n"), 1):
            commands += [
                {"document": path, "line": number, "script": m[1]} for m in _RUN.finditer(line) if m[1] not in known
            ]
            routes += [
                {"document": path, "line": number, "method": m[1], "path": m[2]}
                for m in _ROUTE.finditer(line)
                if not _matches(_shape(m[2]), served.get(m[1], set()) | anywhere)
            ]
    return {
        "commit": index.commit,
        "unknown_commands": commands,
        "unknown_routes": routes,
        "documents_read": len(rows) - skipped,
        "dated_documents_left_out": skipped,
        "routes_without_a_readable_address": sum(not r["path"] for r in index.routes()),
        "basis": "names_only",
    }
