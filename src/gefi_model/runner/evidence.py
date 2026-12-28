"""Checks a run receipt against facts that do not come from it.

A receipt says what the supervisor wrote. This compares it with the grant, the ticket, the candidate, the tests, the
image and the bytes themselves, each taken from where it is kept. `verified` means that they agree. It does not mean
that the tests were honest, or that the guest was contained by more than the named boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal

from pydantic import Field

from gefi_model.canonical import digest, sha256_hex, strict_loads
from gefi_model.contracts import Contract, Integration, parse_timestamp
from gefi_model.contracts.common import Code, Digest, Model, ShortText
from gefi_model.errors import ContractError
from gefi_model.policy.common import Denied
from gefi_model.policy.grants import Grant
from gefi_model.ports import TestManifest
from gefi_model.runner.artifacts import artifacts_match
from gefi_model.runner.boundary import ENDED, GUARANTEES, SLACK_MS, Boundary
from gefi_model.runner.images import ImageContract
from gefi_model.runner.independence import TestIndependence
from gefi_model.runner.journal import Journal

RECEIPT = "gefi.model.run-receipt.v1"
REPORT = "tests.json"


class RunFinding(Model):
    code: Code
    detail: ShortText


class RunVerification(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.run-verification.v1"
    contract: Literal["gefi.model.run-verification.v1"] = "gefi.model.run-verification.v1"

    receipt_digest: Digest
    verdict: Literal["verified", "contradicted", "incomplete"]
    contradictions: tuple[RunFinding, ...]
    missing: tuple[RunFinding, ...]
    not_established: Annotated[tuple[ShortText, ...], Field(min_length=1)]
    integration: Integration
    qualifies: Literal[False] = Field(default=False, description="No receipt qualifies anything by itself.")


@dataclass(frozen=True)
class Facts:
    """None means that nobody could supply it. That leaves the result incomplete; it never counts as agreement."""

    grant: Grant | None = None
    ticket: Mapping[str, Any] | None = None  # as the ledger holds it, with `ticket_id`
    candidate: Mapping[str, Any] | None = None  # the candidate manifest of the ledger
    test_manifest: bytes | None = None
    command_digest: str | None = None  # from the catalogue
    image_digest: str | None = None  # from the registry, after hashing the image
    image_contract: ImageContract | None = None
    artifacts: Mapping[str, bytes] | None = None
    log: bytes | None = None
    journal: Journal | None = None
    noted_head: str | None = None  # of the journal, kept somewhere else


class _Check:
    def __init__(self, receipt: Mapping[str, Any]) -> None:
        self.receipt = receipt
        self.wrong: dict[str, str] = {}
        self.missing: dict[str, str] = {}

    def same(self, code: str, field: str, value: object) -> None:
        if self.receipt.get(field) != value:
            self.wrong.setdefault(code, f"{field} in the receipt is not the independent value.")

    def need(self, name: str, fact: object) -> bool:
        if fact is None:
            self.missing[f"{name}_missing"] = f"No independent {name.replace('_', ' ')} was given."
        return fact is not None


def verify_run(receipt: Mapping[str, Any], facts: Facts) -> RunVerification:
    check = _Check(receipt)
    try:
        _journal(check, facts)
        if receipt["state"] == "refused":
            if receipt["tests"] or not receipt["reason"] or "exit_code" in receipt:
                check.wrong["refusal_with_result"] = "A run that never started reports a result."
        else:
            _authority(check, facts)
            _inputs(check, facts)
            _result(check, facts)
        if parse_timestamp(receipt["finished_at"]) < parse_timestamp(receipt["started_at"] or receipt["finished_at"]):
            check.wrong["times_impossible"] = "The run ended before it began."
        if receipt["contract"] != RECEIPT or receipt["boundary"] not in {item.name.lower() for item in Boundary}:
            check.wrong["receipt_malformed"] = "The contract or the boundary has no known name."
        if receipt["boundary"] == Boundary.CERTIFIED_VM.name.lower():
            check.wrong["boundary_overstated"] = "No virtual machine has been certified, so no run had that boundary."
        if "simulated" in receipt["backend"] and receipt["boundary"] != Boundary.TEST_DOUBLE.name.lower():
            check.wrong["boundary_overstated"] = "A simulated host starts no machine, so it is no boundary."
        if receipt["synthetic"] is not True:
            check.wrong["boundary_overstated"] = "Below a certified machine only synthetic fixtures may run."
    except (KeyError, TypeError, ValueError, AttributeError):
        check.wrong["receipt_malformed"] = "A field is missing or has another type."
    return RunVerification(
        receipt_digest=digest(dict(receipt)),
        verdict="contradicted" if check.wrong else "incomplete" if check.missing else "verified",
        contradictions=tuple(RunFinding(code=code, detail=text) for code, text in check.wrong.items()),
        missing=tuple(RunFinding(code=code, detail=text) for code, text in check.missing.items()),
        not_established=(
            "That the tests were honest. Code under test runs as the same user as the harness",
            "That the guest was contained against a fault in the host's kernel",
            "That the image was not changed between its check and the start",
        ),
        integration=Integration.MOCK,
    )


def _journal(check: _Check, facts: Facts) -> None:
    if not check.need("journal", facts.journal) or facts.journal is None:
        return
    check.need("noted_head", facts.noted_head)
    try:
        facts.journal.verify(facts.noted_head)
        held = facts.journal.receipt_of(check.receipt["request_digest"])
    except Denied:
        check.wrong["journal_broken"] = "The journal is altered, or lacks the head that was noted elsewhere."
        return
    if held != dict(check.receipt):
        check.wrong["receipt_not_in_journal"] = "The journal holds no receipt or another one for this request."


def _authority(check: _Check, facts: Facts) -> None:
    receipt, grant, ticket = check.receipt, facts.grant, facts.ticket
    if check.need("grant", grant) and grant is not None:
        check.same("grant_differs", "grant_digest", grant.digest())
        named = {name.casefold() for name in grant.reviewers}
        if str(receipt["reviewer"]).casefold() not in named or receipt["command"] not in grant.commands:
            check.wrong["outside_grant"] = "The grant does not name this reviewer or this command."
        began = parse_timestamp(receipt["started_at"])
        if not parse_timestamp(grant.not_before) <= began < parse_timestamp(grant.expires_at):
            check.wrong["outside_grant"] = "The run did not begin while the grant was valid."
        usage, budget = receipt["usage"], grant.budget
        if None in (usage["wall_ms"], usage["cpu_ms"], usage["peak_memory_bytes"]):
            check.missing["usage_missing"] = "Nobody measured all of the time and memory that the run used."
        peak = usage["peak_memory_bytes"] or 0
        if receipt["state"] == "exited" and (
            (usage["wall_ms"] or 0) > budget.wall_seconds * 1000 + SLACK_MS
            or (usage["cpu_ms"] or 0) > budget.cpu_seconds * 1000 + SLACK_MS
            or peak > budget.memory_mb * 1024 * 1024
            or receipt["log"]["bytes"] > budget.output_bytes
            or len(receipt["artifacts"]) > grant.limits.artifact_files
            or sum(item["bytes"] for item in receipt["artifacts"]) > grant.limits.artifact_bytes
        ):
            check.wrong["limit_ignored"] = "The run ended normally although it had used more than the grant allows."
    if check.need("ticket", ticket) and ticket is not None:
        check.same("ticket_differs", "ticket_sha256", sha256_hex(str(ticket["ticket_id"]).encode()))
        for name in (
            "grant_digest", "command", "command_digest", "candidate_digest", "test_manifest_digest", "reviewer",
        ):  # fmt: skip
            check.same("ticket_differs", name, ticket[name])


def _inputs(check: _Check, facts: Facts) -> None:
    receipt = check.receipt
    if digest(receipt["candidate"]) != receipt["candidate_digest"]:
        check.wrong["candidate_differs"] = "The listed candidate does not have the digest beside it."
    if check.need("candidate", facts.candidate) and facts.candidate is not None:
        check.same("candidate_differs", "candidate", dict(facts.candidate))
    if check.need("test_manifest", facts.test_manifest) and facts.test_manifest is not None:
        check.same("tests_differ", "test_manifest_digest", sha256_hex(facts.test_manifest))
        wanted = list(TestManifest.model_validate_json(facts.test_manifest).test_ids)
        if [item["test_id"] for item in receipt["tests"]] != wanted:
            check.wrong["tests_differ"] = "The receipt lists other tests than the manifest."
    if check.need("command", facts.command_digest):
        check.same("command_differs", "command_digest", facts.command_digest)
    if check.need("image", facts.image_digest):
        check.same("image_differs", "image_digest", facts.image_digest)
    if check.need("image_contract", facts.image_contract) and facts.image_contract is not None:
        check.same("image_differs", "image_contract_digest", facts.image_contract.digest())
        check.same("image_differs", "image_digest", facts.image_contract.image_digest)
        check.same("image_differs", "harness", facts.image_contract.harness)


def _result(check: _Check, facts: Facts) -> None:
    receipt = check.receipt
    outcomes = {item["outcome"] for item in receipt["tests"]}
    if receipt["state"] != "exited":
        if receipt["state"] not in ENDED or outcomes != {"not_run"} or receipt["artifacts"]:
            check.wrong["result_after_stop"] = "A run that was stopped reports a result."
    elif outcomes != {"not_run"} and receipt["exit_code"] != int(not outcomes <= {"passed", "skipped"}):
        check.wrong["outcome_differs"] = "The outcomes and the exit code disagree."
    try:
        about = TestIndependence.of(receipt)
    except ValueError:
        check.wrong["independence_differs"] = (
            "The verdict on the tests does not belong to this run, or contradicts itself."
        )
    else:
        if about is not None and facts.grant is not None and about.base_sha != facts.grant.base_sha:
            check.wrong["independence_differs"] = "The verdict on the tests is about another base commit."
    if receipt.get("tests_reported_by", "guest") != "guest":
        check.wrong["witness_overstated"] = "Only the guest saw the tests."
    if receipt["boundary"] == Boundary.TEST_DOUBLE.name.lower():
        check.missing["containment_missing"] = "Nothing ran in a guest. A test double invented the answer."
        if receipt["guarantees_proven"]:
            check.wrong["boundary_overstated"] = "A test double cannot prove a guarantee."
    elif set(receipt["guarantees_proven"]) != set(GUARANTEES):
        check.wrong["containment_unproven"] = "A guarantee is missing, and yet the run went on."
    if check.need("artifacts", facts.artifacts) and facts.artifacts is not None:
        if not artifacts_match(receipt, facts.artifacts):
            check.wrong["artifacts_differ"] = "The kept files are not the ones in the receipt."
        elif receipt["state"] == "exited" and outcomes != {"not_run"}:
            try:
                claimed = strict_loads(facts.artifacts.get(REPORT, b""))
            except ContractError:
                claimed = None
            if claimed != {item["test_id"]: item["outcome"] for item in receipt["tests"]}:
                check.wrong["outcome_differs"] = "The guest's report gives other outcomes than the receipt."
    if receipt["log"]["withheld"]:
        check.missing["log_withheld"] = "The log looked like it held a credential and was not kept."
    elif check.need("log", facts.log) and facts.log is not None:
        wanted = (receipt["log"]["sha256"], receipt["log"]["bytes"])
        if (sha256_hex(facts.log), len(facts.log)) != wanted:
            check.wrong["log_differs"] = "The kept log is not the one in the receipt."
