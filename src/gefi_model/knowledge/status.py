"""The state of the research knowledge: freshness, lifecycle, conflicts, duplicates, separation, and a graph of it.

It only reads, and it decides nothing. Reports hold codes, counts and digests. A graph holds IDs and is private.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import digest
from gefi_model.contracts.common import format_timestamp, parse_timestamp
from gefi_model.knowledge.contracts import Claim, ClaimKind
from gefi_model.knowledge.policy import require, rights_for
from gefi_model.knowledge.research import ResearchStore, sources_of
from gefi_model.knowledge.storage import SYSTEMS

Freshness = Literal["fresh", "due_soon", "stale", "revoked"]
Conflict = Literal["not_the_same_time", "revision_changed", "decision_challenged", "weaker_kind", "same_standing"]
NEXT: Mapping[Conflict, str] = {
    "not_the_same_time": "check_whether_both_hold_in_their_period",
    "revision_changed": "read_the_current_revision_again",
    "decision_challenged": "ask_the_decision_owner",
    "weaker_kind": "verify_the_proposal_or_reject_it",
    "same_standing": "independent_check_of_both",
}
"""What a reviewer should do first. It is a reading order, not a resolution."""


def freshness(store: ResearchStore, *, soon_days: int = 7) -> dict[str, Freshness]:
    """State of the current revision of each source."""
    now = store.now
    soon = format_timestamp(parse_timestamp(now) + timedelta(days=soon_days))
    found: dict[str, Freshness] = {}
    for row in store.db.execute(
        "SELECT s.source_id, s.state, r.state AS revision_state, r.fresh_until FROM sources s JOIN revisions r"
        " ON r.source_id = s.source_id AND r.revision = s.current_revision ORDER BY s.source_id"
    ):
        until = row["fresh_until"]
        if "revoked" in (row["state"], row["revision_state"]):
            found[row["source_id"]] = "revoked"
        else:
            found[row["source_id"]] = "stale" if until <= now else "due_soon" if until <= soon else "fresh"
    return found


def release_terms(store: ResearchStore, source_id: str, revision: str, *, use: str = "rag") -> dict[str, Any]:
    """The dates and digest that a reader of this revision has to respect, for example a retrieval library.

    `read_until` is the first end of a right that this use needs, and null while one of them is not granted. Research
    sources have no workspace. `workspace` is null, so that a reader cannot take a private source for a shared one.
    """
    row = store.row("SELECT * FROM revisions WHERE source_id = ? AND revision = ?", source_id, revision)
    require(row, "source_unknown")
    rights = {
        r["kind"]: r
        for r in store.db.execute("SELECT * FROM rights WHERE source_id = ? AND revision = ?", (source_id, revision))
    }
    needed = [rights.get(kind.value) for kind in rights_for(use)]
    ends = [r["expires_at"] for r in needed if r is not None and r["decision"] == "granted"]
    gone = store.tombstone(f"source:{source_id}@{revision}")
    return {
        "source_id": source_id,
        "revision": revision,
        "workspace": None,
        "sha256": row["content_sha256"],
        "known_at": row["observed_at"],
        "fresh_until": row["fresh_until"],
        "read_until": min(ends) if ends and len(ends) == len(needed) else None,
        "withdrawn_at": gone["at"] if gone else None,
        "problems": store.source_problems(source_id, revision, use),
    }


def _claims(store: ResearchStore) -> dict[str, tuple[str, Claim | None]]:
    rows = store.db.execute("SELECT claim_id, state, body FROM claims ORDER BY claim_id")
    return {r["claim_id"]: (r["state"], Claim.model_validate_json(r["body"]) if r["body"] else None) for r in rows}


def lifecycle(store: ResearchStore) -> dict[str, dict[str, Any]]:
    """Recorded state of each claim, and why it can or cannot be served now. The two differ on purpose."""
    found = {}
    for claim_id, (state, body) in _claims(store).items():
        problems = store.problems(claim_id) if body else ["claim_purged"]
        found[claim_id] = {"recorded": state, "usable": not problems, "problems": problems}
    return found


def classify(first: Claim, second: Claim, current: Mapping[str, str]) -> Conflict:
    """The most basic explanation comes first: two claims about different times need not contradict each other."""
    if first.valid_from >= second.expires_at or second.valid_from >= first.expires_at:
        return "not_the_same_time"
    if any(current.get(source) != revision for c in (first, second) for source, revision in sources_of(c.evidence)):
        return "revision_changed"
    kinds = {first.kind, second.kind}
    if len(kinds) == 2 and ClaimKind.ACCEPTED_DECISION in kinds:
        return "decision_challenged"
    if len(kinds) == 2 and ClaimKind.RESEARCH_PROPOSAL in kinds:
        return "weaker_kind"
    return "same_standing"


def conflicts(store: ResearchStore) -> list[dict[str, Any]]:
    """Every open contradiction with its class and the first step for a reviewer."""
    claims = _claims(store)
    current = {r["source_id"]: r["current_revision"] for r in store.db.execute("SELECT * FROM sources")}
    found = []
    for row in store.db.execute("SELECT * FROM contradictions WHERE resolution IS NULL ORDER BY id"):
        left, right = claims[row["left_id"]][1], claims[row["right_id"]][1]
        kind = classify(left, right, current) if left and right else None
        found.append(
            {
                "id": row["id"],
                "claims": [row["left_id"], row["right_id"]],
                "class": kind or "text_purged",
                "next": NEXT[kind] if kind else "close_the_dispute",
            }
        )
    return found


def duplicates(store: ResearchStore) -> dict[str, list[list[str]]]:
    """Same content under two source IDs, and same statement under two claim IDs. Nothing is merged."""
    contents: dict[str, list[str]] = defaultdict(list)
    for row in store.db.execute(
        "SELECT source_id, content_sha256 FROM revisions JOIN sources USING (source_id)"
        " WHERE revision = current_revision AND content_sha256 IS NOT NULL ORDER BY source_id"
    ):
        contents[row["content_sha256"]].append(row["source_id"])
    statements: dict[str, list[str]] = defaultdict(list)
    for claim_id, (_, claim) in _claims(store).items():
        if claim:
            statements[" ".join(claim.statement.casefold().split())].append(claim_id)
    return {
        "sources": sorted(ids for ids in contents.values() if len(ids) > 1),
        "claims": sorted(ids for ids in statements.values() if len(ids) > 1),
    }


def separation(directory: Path) -> dict[str, Any]:
    """Check that each database in a state directory belongs to one known system, and that evaluation data is elsewhere.

    The stamp is read from the file header, so no table of another system is opened.
    """
    names = {value: name for name, value in SYSTEMS.items()}
    found: dict[str, str] = {}
    problems = []
    for path in sorted(directory.glob("*.db")):
        with path.open("rb") as file:
            header = file.read(100)
        if len(header) < 100 or not header.startswith(b"SQLite format 3\x00"):
            problems.append(f"{path.name}:not_a_store")
            continue
        system = names.get(int.from_bytes(header[68:72], "big"))
        if system is None:
            problems.append(f"{path.name}:system_unknown")
        elif system == "evaluation_refs":
            problems.append(f"{path.name}:evaluation_beside_research")
        if path.stat().st_mode & 0o077:
            problems.append(f"{path.name}:readable_by_others")
        found[path.name] = system or "unknown"
    return {"systems": found, "problems": problems}


def report(store: ResearchStore) -> dict[str, Any]:
    """Counts for an operator. A withheld claim is counted under its first reason."""
    claims, open_conflicts, same = lifecycle(store), conflicts(store), duplicates(store)
    rights = Counter(
        f"{right}:{state}"
        for row in store.db.execute("SELECT source_id, current_revision FROM sources WHERE state = 'active'").fetchall()
        for right, state in store.rights_state(*row).items()
    )
    return {
        "as_of": store.now,
        "sources": dict(sorted(Counter(freshness(store).values()).items())),
        "rights": dict(sorted(rights.items())),
        "claims_recorded": dict(sorted(Counter(c["recorded"] for c in claims.values()).items())),
        "claims_usable": sum(c["usable"] for c in claims.values()),
        "claims_withheld": dict(sorted(Counter(c["problems"][0] for c in claims.values() if c["problems"]).items())),
        "conflicts": dict(sorted(Counter(c["class"] for c in open_conflicts).items())),
        "duplicate_groups": {name: len(groups) for name, groups in same.items()},
        "epoch": store.epoch,
    }


def graph(store: ResearchStore, *, use: str = "rag") -> dict[str, Any]:
    """Sources, claims and derivatives with their links, for a later knowledge graph. Private: it names sources.

    No statement or title is in it. Every node says whether it may be used now, so a consumer cannot lose that, and the
    epoch says when to read it again.
    """
    nodes: dict[str, dict[str, Any]] = {}

    def add(node: str, kind: str) -> None:
        problems = store.node_problems(node, use)
        nodes[node] = {"id": node, "kind": kind, "usable": not problems, "because": problems[0] if problems else None}

    for row in store.db.execute("SELECT source_id, revision FROM revisions").fetchall():
        add(f"source:{row['source_id']}@{row['revision']}", "source")
    for row in store.db.execute("SELECT claim_id, kind FROM claims").fetchall():
        add(f"claim:{row['claim_id']}", row["kind"])
    for row in store.db.execute("SELECT id, kind FROM derivatives").fetchall():
        add(row["id"], row["kind"])
    edges = [["rests_on", r["child"], r["parent"]] for r in store.db.execute("SELECT * FROM edges")]
    edges += [
        ["contradicts", f"claim:{r['left_id']}", f"claim:{r['right_id']}"]
        for r in store.db.execute("SELECT * FROM contradictions WHERE resolution IS NULL")
    ]
    for claim_id, (_, claim) in _claims(store).items():
        edges += [["supersedes", f"claim:{claim_id}", f"claim:{old}"] for old in (claim.supersedes if claim else ())]
    require(all(end in nodes for _, *ends in edges for end in ends), "graph_has_loose_edge")
    body = {"use": use, "nodes": [nodes[n] for n in sorted(nodes)], "edges": sorted(edges)}
    return {**body, "epoch": store.epoch, "as_of": store.now, "digest": digest(body)}


def residue(paths: list[Path], needles: list[bytes]) -> list[str]:
    """Names of files that still contain any of the texts, journals included. For a withdrawal drill."""
    found = []
    for path in paths:
        for file in sorted(path.parent.glob(f"{path.name}*")):
            data = file.read_bytes()
            if any(needle in data for needle in needles):
                found.append(file.name)
    return found


def readable(path: Path) -> bool:
    """Whether a store opens and passes SQLite's own check, for use after a purge."""
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=rw", uri=True)) as db:
            return bool(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    except sqlite3.DatabaseError:
        return False
