"""Counterfactual runs of one test through the `Executor` port. This package never starts a process itself."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Literal, Protocol

from gefi_model.adapters.repo.git import Git
from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import Integration, ToolRequest
from gefi_model.ports import Executor, TestManifest, TestReport

Outcome = Literal["passed", "failed", "not_run", "unavailable"]


@dataclass(frozen=True)
class Seen:
    outcome: Outcome
    patch_digest: str
    receipt_digest: str | None = None
    wall_ms: int | None = None
    note: str | None = None


class Replayer(Protocol):
    @property
    def integration(self) -> Integration: ...

    def run(self, revert: Collection[str]) -> Seen:
        """The failing test on the failing commit, with these files put back to the good commit."""
        ...


def reverse_patch(git: Git, good: str, bad: str, revert: Collection[str]) -> bytes:
    """A patch on the failing commit. Empty when nothing is reverted, which is the unchanged control."""
    if not revert:
        return b""
    return git.run(
        "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color",
        "--src-prefix=a/", "--dst-prefix=b/", bad, good, "--", *(f":(top,literal){p}" for p in sorted(revert)),
    )  # fmt: skip


RequestFactory = Callable[[str, str, int], ToolRequest]
"""(patch digest, test manifest digest, number of this run) -> a `run-tests` request on the failing commit"""


class PortReplayer:
    """Runs each counterfactual as one `run-tests` request. The executor owns isolation, budgets and refusals."""

    def __init__(
        self, executor: Executor, request: RequestFactory, git: Git, good: str, bad: str, test_id: str
    ) -> None:
        self.executor, self.request, self.git = executor, request, git
        self.good, self.bad, self.test_id, self.count = good, bad, test_id, 0

    @property
    def integration(self) -> Integration:
        return self.executor.integration

    def run(self, revert: Collection[str]) -> Seen:
        patch = reverse_patch(self.git, self.good, self.bad, revert)
        manifest = canonical_bytes(TestManifest(test_ids=(self.test_id,)).to_wire())
        key, tests = sha256_hex(patch), sha256_hex(manifest)
        self.count += 1
        request = self.request(key, tests, self.count)
        if request.base_sha != self.bad:
            raise ValueError("the request must be on the failing commit")
        result = self.executor.execute(request, {key: patch, tests: manifest})
        wall = result.usage.wall_ms
        if result.request_digest != request.digest() or result.status not in ("succeeded", "failed"):
            code = result.failure.code if result.failure else result.status
            return Seen("unavailable", key, result.digest(), wall, code)
        try:
            report = TestReport.model_validate_json(canonical_bytes(result.output))
        except ValueError:
            return Seen("unavailable", key, result.digest(), wall, "no_test_report")
        mine = [t.outcome for t in report.tests if t.test_id == self.test_id]
        outcome: Outcome = "not_run"
        if mine == ["passed"] and result.status == "succeeded":
            outcome = "passed"
        elif mine == ["failed"]:
            outcome = "failed"
        return Seen(outcome, key, result.digest(), wall)
