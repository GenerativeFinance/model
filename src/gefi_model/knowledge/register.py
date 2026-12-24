"""Read the Master Register as claims about resources, not as decisions (issue #4, step 1).

Input is a read-only CSV or sheet export. Column names match the product's register contract v2. Nothing here writes to
the register. A cell that says a right is granted is still only text in a cell, so every right starts as `unknown`
until a rights officer decides it. Rows are never merged: exact metadata matches become proposals for a person.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from gefi_model.canonical import digest
from gefi_model.knowledge.contracts import Right
from gefi_model.knowledge.policy import identifier, require
from gefi_model.knowledge.research import ResearchStore

RESOURCE_COLUMNS = (
    "Agent",
    "Wave",
    "Source file",
    "Entry ID",
    "Resource",
    "Category",
    "Engineering purpose",
    "Official URL",
    "Version / revision",
    "License",
    "Storage / indexing rights",
    "RAG rights",
    "Commercial reuse rights",
    "Training rights",
    "Redistribution rights",
    "Requirements / size",
    "Priority",
    "Verification",
    "Acquisition",
    "Agent ID",
    "Review date",
    "Next action",
)
EVIDENCE_COLUMNS = (
    "Agent",
    "Wave",
    "Source file",
    "Entry ID",
    "Agent ID",
    "UTC date",
    "Claim / field",
    "Official URL",
    "Quote / locator",
    "Revision",
    "Result",
    "Rights / restrictions",
    "Next action",
)
TABS = {"resources": RESOURCE_COLUMNS, "evidence": EVIDENCE_COLUMNS}
MAX_ROWS = 20_000

_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r")
_PLAIN = re.compile(r"[+-]?\d+(\.\d+)?([eE][+-]?\d+)?|[-\u2013\u2014]+")


def formula_risk(cell: str) -> bool:
    """Whether a spreadsheet would run this text. Plain numbers and dash placeholders are safe."""
    text = cell.strip(" ")
    return bool(text) and not _PLAIN.fullmatch(text) and text.startswith(_FORMULA_LEADS)


def inert_cell(cell: str) -> str:
    """Make a value safe to open in a spreadsheet. Use this for every CSV or TSV that leaves the system."""
    return "'" + cell if formula_risk(cell) else cell


def _url(value: str) -> str:
    parts = urlsplit(value.strip())
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}" + (
        f"?{parts.query}" if parts.query else ""
    )


def read_tab(tab: str, rows: list[list[str]]) -> dict[str, Any]:
    """Return records and staged rows. Every input row ends up in exactly one of the two."""
    columns = TABS[tab]
    require(rows and tuple(rows[0]) == columns, "register_header_mismatch")
    require(len(rows) - 1 <= MAX_ROWS, "register_too_large")
    staged: list[dict[str, Any]] = []
    by_key: dict[tuple[str, ...], list[tuple[int, dict[str, str]]]] = defaultdict(list)
    for number, row in enumerate(rows[1:], 2):
        if len(row) != len(columns):
            staged.append({"row": number, "reason": "width_mismatch"})
        elif not all(row[i].strip() for i in (0, 2, 3)):
            staged.append({"row": number, "reason": "identity_missing"})
        elif any(formula_risk(cell) for cell in row):
            staged.append({"row": number, "reason": "formula_cell"})
        else:
            by_key[tuple(cell.strip() for cell in row[:4])].append((number, dict(zip(columns, row, strict=True))))
    records = []
    for key, found in by_key.items():
        contents = {digest(fields) for _, fields in found}
        if len(contents) > 1:
            # An Entry ID is unique only within its agent, wave and file, and sometimes not even there.
            staged += [{"row": number, "reason": "conflicting_identity"} for number, _ in found]
            continue
        records.append(
            {
                "record_id": ":".join(part.replace(" ", "_") or "-" for part in key),
                "row": found[0][0],
                "sha256": contents.pop(),
                "fields": found[0][1],
            }
        )
        staged += [{"row": number, "reason": "repeated_row"} for number, _ in found[1:]]
    return {
        "records": records,
        "staged": sorted(staged, key=lambda item: item["row"]),
        "counts": {"rows": len(rows) - 1, "records": len(records), **Counter(item["reason"] for item in staged)},
    }


def initial_rights(_fields: dict[str, str]) -> dict[Right, str]:
    """Rights that follow from a register row: none, whatever its text says."""
    return dict.fromkeys(Right, "unknown")


def merge_proposals(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Groups with the same address, version and licence. Similar titles are never a reason to propose a merge."""
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for record in records:
        fields = record["fields"]
        address, revision = _url(fields["Official URL"]), fields["Version / revision"].strip()
        if address.startswith(("http://", "https://")) and revision:
            groups[(address, revision, fields["License"].strip())].append(record["record_id"])
    return [
        {"proposal_id": digest(sorted(ids)), "members": sorted(ids), "status": "awaiting_decision"}
        for _, ids in sorted(groups.items())
        if len(ids) > 1
    ]


def decide_identity(store: ResearchStore, proposal: dict[str, Any], *, reviewer: str, same: bool) -> str:
    """Record a person's answer. `canonical_id` then maps members to the first one; the rows stay as they were."""
    store.policy.check("reviewers", reviewer)
    members: list[str] = sorted(map(identifier, proposal["members"]))
    require(len(members) > 1 and proposal["proposal_id"] == digest(members), "proposal_invalid")
    with store.transaction():
        old = store.row("SELECT 1 FROM identity_decisions WHERE proposal_id = ?", proposal["proposal_id"])
        require(old is None, "identity_already_decided")
        if same:
            for member in members:
                require(canonical_id(store, member) == member, "identity_already_mapped")
        store.db.execute(
            "INSERT INTO identity_decisions VALUES (?, ?, ?)", (proposal["proposal_id"], int(same), reviewer)
        )
        if same:
            store.db.executemany("INSERT INTO identity_map VALUES (?, ?)", [(m, members[0]) for m in members[1:]])
        store._audit(reviewer, "identity_decided", proposal["proposal_id"], {"same": same, "members": members})
    return members[0] if same else ""


def canonical_id(store: ResearchStore, record_id: str) -> str:
    row = store.row("SELECT canonical FROM identity_map WHERE record_id = ?", record_id)
    return str(row["canonical"]) if row else record_id
