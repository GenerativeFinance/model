"""`gefi_model.ports.Executor` on top of the broker and the supervisor.

A `ToolRequest` is a request, not authority. The host creates one executor for one authenticated caller and one
registered grant, and the request has to match both. Without a recorded approval the result is `refused` with
`approval_required`, and its output names the `subject_digest` that a reviewer would sign.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import (
    Capability,
    FailureReason,
    Integration,
    Isolation,
    Principal,
    ResourceUsage,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
    format_timestamp,
)
from gefi_model.policy.broker import REQUEST, Broker, Caller
from gefi_model.policy.common import REASONS, Denied, seconds
from gefi_model.policy.grants import Grant
from gefi_model.ports import Blobs, TestReport
from gefi_model.runner.boundary import Boundary
from gefi_model.runner.independence import RunIndependence
from gefi_model.runner.journal import RunKey
from gefi_model.runner.supervisor import RunRecord, Supervisor
from gefi_model.runner.trees import files_of_patch

TOOL, TOOL_VERSION = "run-tests", "1"
_ARGUMENTS = {"patch_digest", "test_manifest_digest"}
_LIMITS = {"wall_exceeded", "cpu_exceeded", "memory_exceeded", "output_exceeded"}
Status = Literal["succeeded", "failed", "refused", "timed_out", "cancelled", "unavailable"]


class IsolatedExecutor:
    def __init__(
        self,
        *,
        supervisor: Supervisor,
        broker: Broker,
        caller: Caller,
        grant: Grant,
        command: str,
        repository: Path,
        clock: Callable[[], int],
    ) -> None:
        self._supervisor, self._broker, self._caller, self._grant = supervisor, broker, caller, grant
        self._command, self._repository, self._clock = command, repository, clock

    @property
    def integration(self) -> Integration:
        """Anything below a certified machine reports `mock`, so that no receipt built on it can qualify."""
        certified = self._supervisor.boundary is Boundary.CERTIFIED_VM
        return Integration.INTEGRATED if certified else Integration.MOCK

    def cancel(self, request_id: str) -> None:
        self._supervisor.cancel(request_id)

    def independence(self, request: ToolRequest) -> dict[str, Any] | None:
        """`gefi.model.run-independence.v1` for a finished run of this request.

        None if there is none: the run was refused or stopped, or the supervisor does not look. That is no independence.
        """
        receipt = self._witness_receipt(request)
        found = None if receipt is None else RunIndependence.of(receipt)
        return None if found is None else found.to_wire()

    def statement(self, request: ToolRequest, result: ToolResult, issued_by: Principal) -> dict[str, Any] | None:
        """The same verdict for the controller, in the form `gefi.model.independence-answer.v1` of session 1.

        It names the request, the result and the candidate. None if the journal has no verdict for the request, or if
        it does not say what this result says. It is valid as long as the grant that the run used. A positive setup
        verdict alone leaves outcome independence undetermined.
        """
        receipt = self._witness_receipt(request)
        found = None if receipt is None else RunIndependence.of(receipt)
        if receipt is None or found is None:
            return None
        if found.base_sha != request.base_sha:
            return None
        known = self._from_record(request, RunRecord(receipt)).to_wire()
        if known != result.to_wire():
            return None  # Somebody changed the result, or it belongs to another run.
        if result.finished_at >= self._grant.expires_at:
            return None
        # The setup verdict does not attest the outcome of code that runs in the test process.
        verdict, reasons = found.verdict, list(found.codes)
        if verdict == "independent":
            verdict, reasons = "undetermined", ["outcome_not_independently_verified"]
        return {
            "contract": "gefi.model.independence-answer.v1",
            "request_digest": request.digest(),
            "result_digest": result.digest(),
            "candidate": {
                "task_digest": request.task_digest,
                "plan_digest": request.plan_digest,
                "repo": self._grant.repo,
                "base_sha": request.base_sha,
                "patch_digest": request.arguments["patch_digest"],
                "test_manifest_digest": request.arguments["test_manifest_digest"],
            },
            "verdict": verdict,
            "reasons": reasons,
            "harness": found.harness,
            "inputs_digest": found.inputs_digest(),
            "issued_by": issued_by.to_wire(),
            "integration": found.integration.value,
            "issued_at": result.finished_at,
            "expires_at": self._grant.expires_at,
        }

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult:
        started = self._clock()
        output: dict[str, Any] = {}
        try:
            patch, manifest = self._inputs(request, blobs)
            if earlier := self._current_receipt(request):
                return self._from_record(request, RunRecord(earlier))  # Delivered twice, run once.
            self._supervisor.check_boundary()
            files = files_of_patch(self._repository, self._grant.base_sha, patch)
            grant_digest, manifest_digest = self._grant.digest(), sha256_hex(manifest)
            current = self._broker.candidate(self._caller, grant_digest, manifest_digest)
            wanted = {path: sha256_hex(content) for path, content in files.items()}
            if {item["path"]: item["after_sha256"] for item in current["manifest"]["files"]} != wanted:
                self._broker.replace_candidate(self._caller, grant_digest, files)
                current = self._broker.candidate(self._caller, grant_digest, manifest_digest)
            output = {
                "candidate_digest": current["candidate_digest"],
                "subject_digest": current["run_subjects"].get(self._command),
            }
            body = {
                "contract": REQUEST,
                "capability": "test_execute",
                "command": self._command,
                "candidate_digest": current["candidate_digest"],
                "test_manifest_digest": manifest_digest,
            }
            ticket = self._broker.invoke(self._caller, grant_digest, canonical_bytes(body))
            key = RunKey(request.request_id, request.digest(), request.task_id, request.fencing_token)
            record = self._supervisor.run(
                key, ticket["ticket_id"], manifest, request.budget, not_after=seconds(request.expires_at)
            )
        except Denied as error:
            return self._result(request, started, _status(error.code), error.code, output=output)
        return self._from_record(request, record)

    def _current_receipt(self, request: ToolRequest) -> dict[str, Any] | None:
        return self._supervisor.current_receipt(
            request.digest(), grant_digest=self._grant.digest(), command=self._command
        )

    def _witness_receipt(self, request: ToolRequest) -> dict[str, Any] | None:
        try:
            self._check_request(request)
            return self._current_receipt(request)
        except Denied:
            return None

    def _check_request(self, request: ToolRequest) -> None:
        grant = self._grant
        if (request.tool, request.tool_version, request.capability) != (TOOL, TOOL_VERSION, Capability.TEST_EXECUTE):
            raise Denied("tool_unsupported")
        if set(request.arguments) != _ARGUMENTS:
            raise Denied("tool_unsupported")
        if request.principal != self._caller.principal or (self._caller.principal, self._caller.session) != (
            grant.principal,
            grant.session,
        ):
            raise Denied("principal_mismatch")
        if (request.task_id, request.task_digest, request.base_sha) != (
            grant.task_id,
            grant.task_digest,
            grant.base_sha,
        ):
            raise Denied("revision_mismatch")
        if grant.budget.exceeded_by(request.budget):
            raise Denied("count_out_of_range")
        if self._clock() < seconds(request.issued_at) or self._supervisor.now() >= seconds(request.expires_at):
            raise Denied("grant_expired")

    def _inputs(self, request: ToolRequest, blobs: Blobs) -> tuple[bytes, bytes]:
        self._check_request(request)
        found = []
        for name in ("patch_digest", "test_manifest_digest"):
            wanted = request.arguments[name]
            data = blobs.get(wanted) if isinstance(wanted, str) else None
            if data is None or sha256_hex(data) != wanted:
                raise Denied("blob_mismatch")
            found.append(data)
        return found[0], found[1]

    def _from_record(self, request: ToolRequest, record: RunRecord) -> ToolResult:
        receipt = record.receipt
        started = seconds(receipt["started_at"] or receipt["finished_at"])
        state, reason = receipt["state"], receipt["reason"]
        if state != "exited":
            code = reason or state
            return self._result(request, started, _status(code), code, output={"run_receipt": receipt}, receipt=receipt)
        proven = "no_network" in receipt["guarantees_proven"]
        report = TestReport(
            tests=record.tests,
            toolchain=(ToolchainEntry(name="guest-image", version="1", digest=receipt["image_digest"]),),
            isolation=Isolation(
                profile=receipt["backend"],
                network="denied" if proven else "unknown",
                enforced=proven,
            ),
        )
        outcomes = {item.outcome for item in record.tests}
        good = receipt["exit_code"] == 0 and "passed" in outcomes and outcomes <= {"passed", "skipped"}
        return self._result(
            request,
            started,
            "succeeded" if good else "failed",
            None if good else "tests_not_passed",
            output=report.to_wire(),
            exit_code=receipt["exit_code"],
            truncated=receipt["log"]["truncated"],
            receipt=receipt,
        )

    def _result(
        self,
        request: ToolRequest,
        started: int,
        status: Status,
        code: str | None,
        *,
        output: dict[str, Any],
        exit_code: int | None = None,
        truncated: bool = False,
        receipt: dict[str, Any] | None = None,
    ) -> ToolResult:
        message = REASONS.get(code or "", "The run did not end with every test passed.")
        failure = None if code is None else FailureReason(code=code, message=message)
        if receipt is None:
            finished_at = format_timestamp(datetime.fromtimestamp(max(started, self._clock()), UTC))
            integration = self.integration
            usage = ResourceUsage()
        else:
            finished_at = receipt["finished_at"]
            integration = Integration.INTEGRATED if receipt["boundary"] == "certified_vm" else Integration.MOCK
            usage = _usage(receipt)
        return ToolResult(
            request_id=request.request_id,
            request_digest=request.digest(),
            status=status,
            failure=failure,
            exit_code=exit_code,
            output=output,
            truncated=truncated,
            usage=usage,
            integration=integration,
            started_at=format_timestamp(datetime.fromtimestamp(started, UTC)),
            finished_at=finished_at,
        )


def _status(code: str) -> Status:
    if code == "run_cancelled":
        return "cancelled"
    if code == "wall_exceeded":
        return "timed_out"
    if code in _LIMITS:
        return "failed"
    return "unavailable" if code in ("isolation_unavailable", "supervisor_busy") else "refused"


def _usage(receipt: dict[str, Any]) -> ResourceUsage:
    """A run that never started measured nothing, which is not the same as zero."""
    if "usage" not in receipt:
        return ResourceUsage()
    usage, peak = receipt["usage"], receipt["usage"]["peak_memory_bytes"]
    return ResourceUsage(
        wall_ms=usage["wall_ms"],
        cpu_ms=usage["cpu_ms"],
        peak_memory_mb=None if peak is None else peak // (1024 * 1024),
        output_bytes=receipt["log"]["bytes"],
        cost_microusd=0,
    )
