"""Could the candidate steer the tests that judged it? (issue 162)

The controller cannot see that. The runner that prepared the folder can, because it knows which configuration, setup
files and imports came from the base commit. This file holds the form of its answer and what the controller makes of it.
Only one clear answer about exactly this run counts. Anything else leaves a reason for a person, and no answer approves
anything.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal, Protocol, Self

from pydantic import Field, model_validator

from gefi_model.canonical import canonical_bytes
from gefi_model.contracts import (
    CandidateBinding,
    Contract,
    ExecutionReceipt,
    FailureReason,
    Integration,
    Principal,
    ToolRequest,
    ToolResult,
    parse_timestamp,
)
from gefi_model.contracts.common import Digest, Identifier, Timestamp, inconsistent, require_order, require_unique
from gefi_model.controller.patch import among_tests, steers_tests
from gefi_model.ports import Blobs, Executor


class IndependenceAnswer(Contract):
    """What the runner knows about one run. It says nothing about whether the tests passed."""

    CONTRACT: ClassVar[str] = "gefi.model.independence-answer.v1"
    contract: Literal["gefi.model.independence-answer.v1"] = "gefi.model.independence-answer.v1"

    request_digest: Digest
    result_digest: Digest
    candidate: CandidateBinding
    verdict: Literal["independent", "not_independent", "undetermined", "unsupported"] = Field(
        description="`independent`: everything that chose, set up and judged the tests came from the base commit."
        " `undetermined`: something could not be resolved. `unsupported`: nobody can tell for this test runner."
    )
    reasons: Annotated[tuple[Identifier, ...], Field(max_length=32)] = Field(
        default=(), description="Stable codes. Required exactly when the verdict is not `independent`."
    )
    harness: Identifier = Field(description="The test runner, such as `python-pytest`.")
    inputs_digest: Digest | None = Field(
        default=None,
        description="Runner version, configuration, selected tests, setup files and what they import, as used.",
    )
    issued_by: Principal
    integration: Integration
    issued_at: Timestamp
    expires_at: Timestamp

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.verdict == "independent") != (not self.reasons):
            raise inconsistent("reasons are required exactly when the verdict is not independent")
        if self.verdict == "independent" and self.inputs_digest is None:
            raise inconsistent("an independent verdict names the inputs that it looked at")
        require_unique(list(self.reasons), "reason")
        require_order(self.issued_at, self.expires_at, "independence")
        if self.issued_at == self.expires_at:
            raise inconsistent("the statement would never be valid")
        return self


class IndependenceSource(Protocol):
    """Session 4. Answers for one finished run, or None if it does not know it. It starts nothing."""

    def about(self, request_digest: str, result_digest: str) -> IndependenceAnswer | None: ...


class Runner(Executor, Protocol):
    """An executor whose runner also knows where the tests came from."""

    def statement(self, request: ToolRequest, result: ToolResult, issued_by: Principal) -> dict[str, Any] | None:
        """An `IndependenceAnswer` in wire form, or None if the runner does not know this run."""
        ...


class Witness:
    """An executor that can also say what its runner knows about each run it made.

    Give the same one to `run_tests`, to the evaluator that replays, and to the controller as `independence`. It knows
    only the runs of this process. After a restart it answers nothing, which leaves a reason for a person.
    """

    def __init__(self, runner: Runner, principal: Principal) -> None:
        self._runner, self._principal = runner, principal
        self._runs: dict[tuple[str, str], tuple[ToolRequest, ToolResult]] = {}

    @property
    def integration(self) -> Integration:
        return self._runner.integration

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult:
        result = self._runner.execute(request, blobs)
        self._runs[request.digest(), result.digest()] = request, result
        return result

    def cancel(self, request_id: str) -> None:
        self._runner.cancel(request_id)

    def about(self, request_digest: str, result_digest: str) -> IndependenceAnswer | None:
        run = self._runs.get((request_digest, result_digest))
        found = None if run is None else self._runner.statement(*run, self._principal)
        return None if found is None else IndependenceAnswer.model_validate_json(canonical_bytes(found))


def ask(source: IndependenceSource | None, receipt: ExecutionReceipt) -> IndependenceAnswer | None:
    """A source that fails has given no answer."""
    if source is None:
        return None
    try:
        found = source.about(receipt.request_digest, receipt.result_digest)
    except Exception:  # noqa: BLE001 - see docstring
        return None
    return found if isinstance(found, IndependenceAnswer) else None


def objection(found: IndependenceAnswer | None, receipt: ExecutionReceipt, now: datetime) -> tuple[str, str] | None:
    """Why this run cannot count as judged by independent tests. None if it can."""
    if found is None:
        return "independence_unknown", "Nobody could say whether the candidate steers the tests that judged it"
    if (found.request_digest, found.result_digest, found.candidate) != (
        receipt.request_digest, receipt.result_digest, receipt.candidate,
    ):  # fmt: skip
        return "independence_of_another_run", "The statement about independent tests is about another run"
    if found.issued_by == receipt.actor:
        return "independence_claimed_by_author", "Who made the run also called its tests independent"
    if parse_timestamp(found.issued_at) > now or now >= parse_timestamp(found.expires_at):
        return "independence_stale", "The statement about independent tests is not valid now"
    if found.verdict != "independent":
        code = "tests_not_independent" if found.verdict == "not_independent" else f"independence_{found.verdict}"
        said = f"The runner {found.harness} calls the tests {found.verdict}: {', '.join(found.reasons)}"
        return code, said[:500]
    if found.integration is not Integration.INTEGRATED:
        return "independence_is_mock", "The statement about independent tests comes from a mock"
    return None


def objections(
    answers: Iterable[tuple[IndependenceAnswer | None, ExecutionReceipt]], changed: Iterable[str], now: datetime
) -> tuple[FailureReason, ...]:
    """One reason per code. Some changes leave the judgement to a person whatever the runner says: a file that steers
    tests, and anything among the tests, because a runner may take a helper there for code under test."""
    changed = tuple(changed)
    found = dict(o for answer, receipt in answers if (o := objection(answer, receipt, now)) is not None)
    if named := [path for path in changed if steers_tests(path)]:
        found["harness_changed_by_plan"] = f"The plan allows a change of how tests run, in {len(named)} files"
    if beside := [path for path in changed if among_tests(path)]:
        found["tests_changed_by_candidate"] = f"The candidate changes {len(beside)} files among the tests"
    return tuple(FailureReason(code=code, message=message) for code, message in found.items())
