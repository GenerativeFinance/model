"""What moved, changed or went stale between two indexed commits, and whether an old citation still holds."""

from __future__ import annotations

import re
from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index
from gefi_model.contracts.evidence import GitLocator


def _symbols(index: Index) -> dict[tuple[str, str, str], str]:
    rows = index.db.execute(
        "SELECT f.path,s.qualname,s.kind,coalesce(s.digest,'') FROM symbols s JOIN files f ON f.id=s.file ORDER BY s.id"
    )
    return {(p, q, k): d for p, q, k, d in rows}


def _handler(index: Index, route: dict[str, Any]) -> bytes:
    """The route call without its own path, so a renamed route still compares equal."""
    text = index.lines(route["file"], route["start"], route["end"])
    return re.sub(rb"\s+", b" ", text.replace(route["path"].encode(), b"", 1))


def _packages(index: Index) -> dict[tuple[str, str], int]:
    rows = index.db.execute(
        "SELECT src,target,min(line) FROM edges WHERE status='external' AND kind!='call' GROUP BY 1,2"
    )
    return {(s, t): n for s, t, n in rows}


def _references(index: Index, live: bool) -> dict[tuple[str, str, str], tuple[int, str | None]]:
    marks = "('resolved','lexical')" if live else "('unresolved')"
    rows = index.db.execute(
        f"SELECT kind,src,target,line,dst FROM edges WHERE target IS NOT NULL AND status IN {marks} ORDER BY id"  # noqa: S608
    )
    return {(k, s, t): (n, d) for k, s, t, n, d in rows}


def compare(git: Git, old: Index, new: Index) -> dict[str, Any]:
    """Facts first (`moved`, `removed`), guesses in fields named `candidates`."""
    changed = git.changes(old.commit, new.commit)
    gone = {p: before for p, (_, before, after) in changed.items() if after is None}
    came = {p: after for p, (_, before, after) in changed.items() if before is None}
    by_blob: dict[str, list[str]] = {}
    for path, blob in came.items():
        by_blob.setdefault(str(blob), []).append(path)
    moved = [{"from": p, "to": to[0]} for p, b in sorted(gone.items()) if len(to := by_blob.get(str(b), [])) == 1]
    settled = {m["from"] for m in moved} | {m["to"] for m in moved}

    before, after = _symbols(old), _symbols(new)
    held: dict[str, list[tuple[str, str, str]]] = {}
    for key, digest in after.items():
        if digest and key not in before:
            held.setdefault(digest, []).append(key)
    symbols: dict[str, list[dict[str, Any]]] = {"added": [], "removed": [], "changed": [], "moved": []}
    arrived = set()
    for key, digest in before.items():
        path, name, kind = key
        if key in after:
            if after[key] != digest:
                symbols["changed"].append({"path": path, "symbol": name, "kind": kind})
            continue
        same = [k for k in held.get(digest, []) if k[1:] == (name, kind)] if digest else []
        if len(same) == 1:
            symbols["moved"].append({"symbol": name, "kind": kind, "from": path, "to": same[0][0]})
            arrived.add(same[0])
        else:
            symbols["removed"].append({"path": path, "symbol": name, "kind": kind})
    symbols["added"] = [
        {"path": k[0], "symbol": k[1], "kind": k[2]} for k in after if k not in before and k not in arrived
    ]
    shares: dict[tuple[str, str], int] = {}
    for m in symbols["moved"]:
        if m["from"] in gone and m["to"] in came and m["from"] not in settled and m["to"] not in settled:
            shares[(m["from"], m["to"])] = shares.get((m["from"], m["to"]), 0) + 1

    had, has = ({(r["method"], r["path"], r["file"]): r for r in i.routes() if r["path"]} for i in (old, new))
    removed, added = [r for k, r in had.items() if k not in has], [r for k, r in has.items() if k not in had]
    renamed = []
    for route in list(removed):
        twin = [r for r in added if r["method"] == route["method"] and _handler(new, r) == _handler(old, route)]
        if len(twin) == 1:
            renamed.append(
                {"method": route["method"], "from": route["path"], "to": twin[0]["path"], "file": twin[0]["file"]}
            )

    packages, now = _packages(old), _packages(new)
    kept = {t for _, t in now}
    live, dead, alive = _references(old, True), _references(new, False), _references(new, True)
    return {
        "from": old.commit,
        "to": new.commit,
        "files": {
            "moved": moved,
            "move_candidates": [{"from": a, "to": b, "symbols": n} for (a, b), n in sorted(shares.items())],
            "removed": sorted(p for p in gone if p not in settled),
            "added": sorted(p for p in came if p not in settled),
            "changed": sorted(p for p, (_, a, b) in changed.items() if a and b),
        },
        "symbols": symbols,
        "routes": {
            "removed": [{"method": r["method"], "path": r["path"], "file": r["file"]} for r in removed],
            "added": [{"method": r["method"], "path": r["path"], "file": r["file"]} for r in added],
            "rename_candidates": renamed,
        },
        "dependencies_removed": [
            {"path": p, "package": t, "still_used_elsewhere": t in kept}
            for p, t in sorted(packages)
            if (p, t) not in now
        ],
        "stale_references": [
            {"kind": k, "path": s, "line": n, "target": t, "was": live[(k, s, t)][1]}
            for (k, s, t), (n, _) in sorted(dead.items())
            if (k, s, t) in live and (k, s, t) not in alive
        ],
    }


def check_citation(git: Git, cited: GitLocator, commit: str) -> dict[str, Any]:
    """Does a citation still hold at `commit`? `current`, `moved` (with the new place) or `stale`."""
    tree, path = git.ls_tree(git.commit(commit)), cited.path
    origin = git.ls_tree(cited.commit_sha, path).get(path)
    if origin is None or origin[1] != cited.blob_sha:
        return {"status": "invalid", "reason": "blob_not_at_cited_commit"}
    entry = tree.get(path)
    if entry and entry[1] == cited.blob_sha:
        return {"status": "current", "path": path, "line_start": cited.line_start, "line_end": cited.line_end}
    same = [p for p, (_, blob) in tree.items() if blob == cited.blob_sha]
    if len(same) == 1:
        return {"status": "moved", "path": same[0], "line_start": cited.line_start, "line_end": cited.line_end}
    if entry is None:
        return {"status": "stale", "reason": "path_removed"}
    if cited.line_start is None or cited.line_end is None:
        return {"status": "stale", "reason": "file_changed"}
    blobs = git.blobs([cited.blob_sha, entry[1]])
    wanted = blobs[cited.blob_sha].split(b"\n")[cited.line_start - 1 : cited.line_end]
    rows, size = blobs[entry[1]].split(b"\n"), cited.line_end - cited.line_start + 1
    if not wanted or not b"".join(wanted).strip():
        return {"status": "stale", "reason": "file_changed"}
    places = [n for n in range(len(rows) - size + 1) if rows[n] == wanted[0] and rows[n : n + size] == wanted]
    if len(places) == 1:
        found = {"path": path, "line_start": places[0] + 1, "line_end": places[0] + size}
        return {"status": "current" if places[0] + 1 == cited.line_start else "moved", **found}
    return {"status": "stale", "reason": "lines_changed" if not places else "lines_ambiguous"}
