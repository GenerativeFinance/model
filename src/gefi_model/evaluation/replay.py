"""The `Evaluator` port: replay a frozen candidate from its bytes under a different identity from its writer.

The evaluator approves only when its own execution passes every named test, inside enforced isolation, with the same
outcomes as the writer reported. It runs nothing itself; the executor of issue #5 does.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from gefi_model.contracts import (
    CandidateBinding,
    Capability,
    EvidenceClass,
    ExecutionReceipt,
    FailureReason,
    Integration,
    Principal,
    ResourceBudget,
    ReviewReceipt,
    ToolRequest,
    ToolResult,
    format_timestamp,
)
from gefi_model.errors import GefiModelError
from gefi_model.ports import Blobs, Executor, TestManifest, TestReport

from .canonical import EvalError, canonical_bytes, digest, sha256_hex

# Files that decide which tests run or what a pass means. A patch can add one far from every protected test.
_RUNNER_FILES = re.compile(
    r"(^|/)(conftest\.py|\.?pytest\.(ini|toml)|tox\.ini|setup\.(cfg|py)|pyproject\.toml|(site|user)customize\.py|[^/]+\.pth"
    r"|package(-lock)?\.json|pnpm-(lock|workspace)\.yaml|yarn\.lock|[jt]sconfig[^/]*\.json"
    r"|\.(npmrc|pnpmfile\.cjs|babelrc[^/]*|mocharc[^/]*)|node_modules/.+"
    r"|(vitest|vite|jest|babel|playwright)[^/]*\.(config|workspace|projects)\.[a-z]+"
    r"|cargo\.(toml|lock)|build\.rs|rust-toolchain(\.toml)?|\.cargo/.+|makefile)$"
)


def _now() -> datetime:
    return datetime.now(UTC)


_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_MOVES = ("rename from ", "rename to ", "copy from ", "copy to ")


def _plain(path: str) -> str | None:
    """The path, or None when Git and this module could read it differently: quoted, escaped or not in simple form."""
    if any(c in '"\\' or not c.isprintable() for c in path) or {"", ".", ".."} & set(path.split("/")):
        return None
    return path.casefold()


def _patched_paths(patch: bytes) -> set[str] | None:
    """Paths named in the headers of a unified diff, or None when a header or a hunk is not in the plain form.

    Used only to refuse, never to grant. Only `\\n` ends a line, as in Git, and hunks are followed by their own counts,
    so a header cannot pass as content nor content as a header.
    """
    out: set[str] = set()
    old = new = 0  # lines that the present hunk still has to give
    ready = False  # a hunk may start here
    before = ""  # the last `---` or `+++` line
    for line in patch.decode("utf-8", "replace").split("\n"):
        if old or new:
            kind = line[:1] or " "
            if kind == "\\":
                continue
            old, new = old - (kind in " -"), new - (kind in " +")
            if kind not in " -+" or old < 0 or new < 0:
                return None
            continue
        if line.startswith("@@"):
            hunk = _HUNK.match(line)
            if hunk is None or not ready:
                return None
            old, new = (int(n) if n is not None else 1 for n in hunk.groups())
            continue
        ready = line.startswith("+++ ") or (ready and line.startswith("\\"))
        names: list[str | None] = []
        if line.startswith("diff --git "):
            both = line.removeprefix("diff --git ").split(" b/")
            plain = len(both) == 2 and both[0].startswith("a/")
            names = [_plain(both[0][2:]), _plain(both[1])] if plain else [None]
        elif line.startswith(("--- ", "+++ ")):
            name, side = line[4:].split("\t")[0], "a/" if line[0] == "-" else "b/"
            if name != "/dev/null":
                names = [_plain(name[2:]) if name.startswith(side) else None]
            elif line[0] == "+" and before == "--- /dev/null":
                return None  # Git then takes it for a file of that name
            before = line
        else:
            names = [_plain(line.removeprefix(move)) for move in _MOVES if line.startswith(move)]
        for item in names:
            if item is None:
                return None
            out.add(item)
    return None if old or new or not out else out


class ReplayEvaluator:
    def __init__(
        self,
        executor: Executor,
        budget: ResourceBudget,
        *,
        identity: str = "evaluator-1",
        clock: Callable[[], datetime] = _now,
        valid_hours: int = 12,
        task_id: str | None = None,
    ) -> None:
        """`task_id` is needed for an executor that checks it against a grant. A candidate carries only its digest."""
        self._executor = executor
        self._budget = budget
        self._principal = Principal(kind="service", id=identity)
        self._clock = clock
        self._valid = timedelta(hours=valid_hours)
        self._task_id = task_id

    @property
    def integration(self) -> Integration:
        return self._executor.integration

    @property
    def principal(self) -> Principal:
        return self._principal

    def replay(
        self, candidate: CandidateBinding, blobs: Blobs, execution: ExecutionReceipt
    ) -> tuple[ExecutionReceipt | None, ReviewReceipt]:
        if execution.actor.id.casefold() == self._principal.id.casefold():
            raise EvalError("self_review", "the writer cannot replay its own candidate")
        why = self._refuse(candidate, blobs, execution)
        if why is not None:
            return None, self._review(candidate, execution, None, "rejected", why)
        manifest = TestManifest.model_validate_json(blobs[candidate.test_manifest_digest])
        request = self._request(candidate, execution)
        try:
            result = self._executor.execute(request, blobs)
        except GefiModelError as error:
            return None, self._review(candidate, execution, None, "inconclusive", (error.code, "The executor refused"))
        if result.request_id != request.request_id or result.request_digest != request.digest():
            why = ("result_not_bound", "The result answers another request")
            return None, self._review(candidate, execution, None, "rejected", why)
        if result.integration is not self._executor.integration:
            why = ("integration_mismatch", "Executor and result disagree about being a mock")
            return None, self._review(candidate, execution, None, "rejected", why)
        if result.status in ("refused", "unavailable", "cancelled", "timed_out") and result.failure is not None:
            why = (result.failure.code, f"The executor did not finish: {result.status}")
            return None, self._review(candidate, execution, None, "inconclusive", why)
        try:
            report = TestReport.model_validate_json(canonical_bytes(result.output))
        except (ValidationError, GefiModelError):
            why = ("report_invalid", "The executor returned no valid test report")
            return None, self._review(candidate, execution, None, "inconclusive", why)
        verdict, why = self._judge(manifest, report, result, execution)
        receipt = self._receipt(candidate, execution, request, result, report, why if verdict == "rejected" else None)
        if receipt is None:
            why = why or ("report_inconsistent", "The result contradicts its own test report")
            return None, self._review(candidate, execution, None, "rejected", why)
        return receipt, self._review(candidate, execution, receipt, verdict, why)

    def _refuse(self, candidate: CandidateBinding, blobs: Blobs, execution: ExecutionReceipt) -> tuple[str, str] | None:
        if execution.candidate != candidate:
            return "candidate_changed", "The writer's receipt names another candidate"
        for name in (candidate.patch_digest, candidate.test_manifest_digest):
            if name not in blobs:
                return "bytes_missing", "The patch or the test manifest was not supplied"
            if sha256_hex(blobs[name]) != name:
                return "bytes_changed", "Supplied bytes do not match their digest"
        try:
            manifest = TestManifest.model_validate_json(blobs[candidate.test_manifest_digest])
        except ValidationError:
            return "manifest_invalid", "The test manifest is malformed"
        touched = _patched_paths(blobs[candidate.patch_digest])
        if touched is None:
            return "patch_unreadable", "The patch has a header or a hunk that cannot be read with certainty"
        if touched & {item.path.casefold() for item in manifest.protected}:
            return "protected_test_changed", "The patch changes a file that judges it"
        if any(_RUNNER_FILES.search(path) for path in touched):
            return "test_runner_changed", "The patch changes how tests run; a person must judge it"
        return None

    def _request(self, candidate: CandidateBinding, execution: ExecutionReceipt) -> ToolRequest:
        now = self._clock()
        key = digest(["replay", self._principal.id, candidate.to_wire(), execution.digest()])
        return ToolRequest(
            request_id=f"replay-{key[:32]}",
            idempotency_key=key,
            task_id=self._task_id or f"task-{candidate.task_digest[:32]}",
            task_digest=candidate.task_digest,
            plan_digest=candidate.plan_digest,
            step_id="independent-replay",
            base_sha=candidate.base_sha,
            attempt=1,
            fencing_token=execution.fencing_token,
            principal=self._principal,
            tool="run-tests",
            tool_version="1",
            capability=Capability.TEST_EXECUTE,
            arguments={"patch_digest": candidate.patch_digest, "test_manifest_digest": candidate.test_manifest_digest},
            budget=self._budget,
            issued_at=format_timestamp(now),
            expires_at=format_timestamp(now + timedelta(seconds=self._budget.wall_seconds + 60)),
        )

    def _judge(
        self, manifest: TestManifest, report: TestReport, result: ToolResult, execution: ExecutionReceipt
    ) -> tuple[str, tuple[str, str] | None]:
        mine = {test.test_id: test.outcome for test in report.tests}
        theirs = {test.test_id: test.outcome for test in execution.tests}
        if len(mine) != len(report.tests):
            return "rejected", ("test_duplicate", "The report lists one test twice")
        if any(mine.get(name) != "passed" for name in manifest.test_ids):
            return "rejected", ("required_test_not_passed", "A named test failed, was skipped or did not run")
        if any(outcome not in ("passed", "skipped") for outcome in mine.values()):
            return "rejected", ("regression", "A test outside the named set failed")
        if result.status != "succeeded":
            return "rejected", ("execution_not_successful", f"The executor reported {result.status}")
        if execution.status != "passed" or mine != theirs:
            return "rejected", ("replay_diverged", "The writer's receipt reports other outcomes")
        if not report.isolation.enforced or report.isolation.network != "denied":
            return "inconclusive", ("isolation_not_enforced", "The replay was not contained")
        if result.truncated:
            return "inconclusive", ("output_truncated", "Part of the output is missing")
        return "approved", None

    def _receipt(
        self,
        candidate: CandidateBinding,
        execution: ExecutionReceipt,
        request: ToolRequest,
        result: ToolResult,
        report: TestReport,
        failure: tuple[str, str] | None,
    ) -> ExecutionReceipt | None:
        mock = result.integration is Integration.MOCK
        reproduced = EvidenceClass.SYNTHETIC_BENCHMARK if mock else EvidenceClass.REPRODUCED
        try:
            return ExecutionReceipt(
                receipt_id=f"replay-{request.idempotency_key[:32]}",
                candidate=candidate,
                purpose="replay",
                request_digest=request.digest(),
                result_digest=result.digest(),
                actor=self._principal,
                attempt=request.attempt,
                fencing_token=execution.fencing_token,
                toolchain=report.toolchain,
                isolation=report.isolation,
                status="failed" if failure else "passed",
                failure=FailureReason(code=failure[0], message=failure[1]) if failure else None,
                tests=report.tests,
                usage=result.usage,
                evidence_class=EvidenceClass.FAILED if failure else reproduced,
                integration=result.integration,
                exposed_to_fix=execution.exposed_to_fix,
                started_at=result.started_at,
                finished_at=result.finished_at,
            )
        except (ValidationError, GefiModelError):
            return None

    def _review(
        self,
        candidate: CandidateBinding,
        execution: ExecutionReceipt,
        replay: ExecutionReceipt | None,
        verdict: str,
        why: tuple[str, str] | None,
    ) -> ReviewReceipt:
        now = self._clock()
        values = {
            "receipt_id": f"review-{execution.digest()[:32]}",
            "kind": "independent_replay",
            "candidate": candidate,
            "execution_receipt_digest": execution.digest(),
            "replay_receipt_digest": replay.digest() if replay else None,
            "proposer": execution.actor,
            "reviewer": self._principal,
            "verdict": verdict,
            "reasons": () if why is None else (FailureReason(code=why[0], message=why[1]),),
            "integration": self.integration,
            "reviewed_at": format_timestamp(now),
            "expires_at": format_timestamp(now + self._valid),
        }
        return ReviewReceipt.model_validate(values)
