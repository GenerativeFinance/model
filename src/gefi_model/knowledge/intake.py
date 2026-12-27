"""Check exports of the research registers before anything reads them (issues #4, #8, #35).

A person who may open a register exports it and says what each file is. This module compares that statement with the
bytes, with the package before it and between registers. It prints counts, codes and digests, never a row. It cannot
fetch anything, and it adds no entry that an export does not have.
"""

from __future__ import annotations

import hashlib
import hmac
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts.common import Count, Digest, Identifier, Model, ShortText, Timestamp, inconsistent
from gefi_model.errors import GefiModelError
from gefi_model.knowledge.catalogue import CLAIMED, KINDS, Authority, Kind, compile_catalogue, read_export, reconcile
from gefi_model.knowledge.policy import require
from gefi_model.knowledge.register import read_tab
from gefi_model.knowledge.tabular import read_csv

Domain = Literal["financial_research", "engineering_knowledge", "model_evaluation", "approved_lessons"]
SYSTEM: Mapping[Domain, str] = {
    "financial_research": "research",
    "engineering_knowledge": "repository",
    "model_evaluation": "evaluation_refs",
    "approved_lessons": "experience",
}
"""Which knowledge system may hold a domain. Nothing moves from one to another."""


class RegisterFile(Model):
    """What the exporter says about one file."""

    source_id: Identifier
    title: ShortText = Field(description="Of the document in Drive.")
    revision: Identifier = Field(description="As the service gave it, not a date that somebody typed.")
    modified_at: Timestamp
    exported_at: Timestamp
    exported_by: Identifier
    owner: Identifier = Field(description="Who answers for the document and its rights.")
    domain: Domain
    shape: Literal["resources", "evidence", "catalogue"]
    sha256: Digest
    rows: Count = Field(description="Without the header, as counted in the source.")
    complete: bool
    authority: Authority | None = None
    covers: Annotated[tuple[Kind, ...], Field(max_length=3)] = ()

    @model_validator(mode="after")
    def _whole(self) -> RegisterFile:
        if {self.authority is not None, bool(self.covers)} != {self.shape == "catalogue"}:
            raise inconsistent("exactly a catalogue names its authority and the kinds it covers")
        if self.exported_at < self.modified_at:
            raise inconsistent("an export is made after the last change")
        return self


VAGUE = frozenset({"latest", "current", "head", "tbd", "unknown", "draft"})


def check_package(
    listed: Iterable[RegisterFile],
    files: Mapping[str, bytes],
    *,
    key: bytes,
    now: str,
    expected: Iterable[str] = (),
    previous: Mapping[str, Any] | None = None,
    unlisted: int = 0,
) -> dict[str, Any]:
    """Compare statements, bytes, the last report and the registers with each other.

    `files` is by source ID. `expected` names the registers that should have come. `key` hides the IDs in the report, so
    two private reports can be compared and a public one gives nothing to guess against. `unlisted` counts files that
    came along and that nobody described.
    """
    require(len(key) >= 32, "key_too_short")
    given = list(listed)
    names = [item.source_id for item in given]
    require(len(set(names)) == len(names), "register_repeated")
    before = dict(previous.get("registers", {})) if previous else {}
    registers: dict[str, dict[str, Any]] = {}
    exports, versions = [], Counter[str]()
    copies = Counter(sha256_hex(files[name]) for name in names if name in files)
    for item in given:
        problems, entries, staged = _file(item, files.get(item.source_id), now)
        if item.source_id in files and copies[sha256_hex(files[item.source_id])] > 1:
            problems.append("same_content_as_another")
        known = before.get(item.source_id)
        if known:
            if known["revision"] == item.revision and known["sha256"] != item.sha256:
                problems.append("same_revision_other_content")
            if known["modified_at"] > item.modified_at:
                problems.append("older_than_previous")
        hidden = {_hide(key, name): content for name, content in entries.items()}
        old = known["entries"] if known else {}
        registers[item.source_id] = {
            "revision": item.revision,
            "sha256": item.sha256,
            "modified_at": item.modified_at,
            "system": SYSTEM[item.domain],
            "stated_rows": item.rows,
            "entries": dict(sorted(hidden.items())),
            "ids_sha256": digest(sorted(hidden)),
            "staged": dict(sorted(Counter(staged).items())),
            "problems": sorted(set(problems)),
            "since_previous": {
                "added": len(hidden.keys() - old.keys()),
                "gone": len(old.keys() - hidden.keys()),
                "changed": sum(hidden[k] != old[k] for k in hidden.keys() & old.keys()),
            }
            if known
            else None,
        }
        if item.shape == "catalogue" and not problems:
            exports.append(_export(item, files[item.source_id]))
    for export in exports:
        versions.update({row.model_id for row in export.rows})
    absent = sorted((set(expected) | set(before)) - set(names))
    catalogue = compile_catalogue(exports)
    objections = Counter(p for model_id in catalogue.entries for p in catalogue.problems(model_id))
    counts = reconcile(catalogue)
    unlisted += len(files.keys() - set(names))
    ready = (
        bool(given)
        and not absent
        and not unlisted
        and not any(r["problems"] or r["staged"] for r in registers.values())
    )
    return {
        "report": "gefi.model.register-intake.v1",
        "checked_at": now,
        "ready_for_review": ready,
        "admitted": False,  # Rights and admission belong to people. A clean package has neither.
        "absent": absent,
        "unlisted_files": unlisted,
        "registers": registers,
        "definitions": {
            "claimed": {k: CLAIMED[k] for k in KINDS},
            "kinds": counts["kinds"],
            "established": counts["established"],
            "in_several_registers": sum(n > 1 for n in versions.values()),
            "objections": dict(sorted(objections.items())),
        },
    }


def public(report: Mapping[str, Any]) -> dict[str, Any]:
    """The part that may leave the private state: counts and codes. Names, revisions and hidden IDs stay behind."""
    kept = ("system", "stated_rows", "staged", "problems", "since_previous")
    registers = [
        {k: item[k] for k in kept} | {"entries": len(item["entries"])} for item in report["registers"].values()
    ]
    rest = {k: v for k, v in report.items() if k not in ("registers", "absent")}
    return rest | {"absent": len(report["absent"]), "registers": registers}


def _hide(key: bytes, name: str) -> str:
    return hmac.new(key, name.encode(), hashlib.sha256).hexdigest()


def _export(item: RegisterFile, raw: bytes) -> Any:
    require(item.authority is not None, "authority_unknown")
    return read_export(
        read_csv(raw),
        source_id=item.source_id,
        revision=item.revision,
        authority=item.authority or "public_issue",
        complete=item.complete,
        covers=item.covers,
    )


def _file(item: RegisterFile, raw: bytes | None, now: str) -> tuple[list[str], dict[str, str], list[str]]:
    """Problems, a content digest for each ID, and the reasons of the rows that were set aside."""
    if raw is None:
        return ["file_absent"], {}, []
    problems = []
    if item.revision.casefold() in VAGUE:
        problems.append("revision_ambiguous")
    if item.exported_at > now:
        problems.append("exported_in_the_future")
    if not item.complete:
        problems.append("not_complete")
    if item.domain == "model_evaluation":
        # Answers and labels belong to the custodian. This side does not even parse them.
        return [*problems, "belongs_to_the_custodian"], {}, []
    if sha256_hex(raw) != item.sha256:
        return [*problems, "content_differs_from_statement"], {}, []
    try:
        table = read_csv(raw)
        if item.shape == "catalogue":
            export = _export(item, raw)
            entries = {row.model_id: row.sha256 for row in export.rows}
            repeated = len(export.rows) - len(entries)
            staged = [reason for _, reason in export.staged] + ["identity_repeated"] * repeated
        else:
            tab = read_tab(item.shape, table)
            entries = {record["record_id"]: record["sha256"] for record in tab["records"]}
            staged = [row["reason"] for row in tab["staged"]]
    except GefiModelError as problem:
        return [*problems, problem.code], {}, []
    if len(table) - 1 != item.rows:
        problems.append("row_count_differs")
    if len(entries) + len(staged) != len(table) - 1:
        problems.append("rows_unaccounted")
    return problems, entries, staged
