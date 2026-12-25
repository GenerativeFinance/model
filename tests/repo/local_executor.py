"""An `Executor` for trusted synthetic trees and for GeFi's own reviewed history. It is not a sandbox: that is #13.

It implements the port exactly, so the investigation code cannot tell it from the isolated one. Everything it returns
says `integration: mock`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from gefi_model.adapters.repo.git import Git
from gefi_model.canonical import digest
from gefi_model.contracts import (
    Capability,
    FailureReason,
    Integration,
    Isolation,
    Principal,
    ResourceBudget,
    ResourceUsage,
    TestOutcome,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
)
from gefi_model.ports import Blobs, TestManifest, TestReport

BUDGET = ResourceBudget(
    wall_seconds=60, cpu_seconds=60, memory_mb=512, disk_mb=512, max_processes=32, output_bytes=1_000_000,
    tool_calls=100, model_tokens=0, max_attempts=1,
)  # fmt: skip
START, END = "2026-12-24T00:00:00Z", "2026-12-25T00:00:00Z"


def factory(bad: str) -> Callable[[str, str, int], ToolRequest]:
    def request(patch: str, manifest: str, number: int) -> ToolRequest:
        return ToolRequest(
            request_id=f"replay-{number}", idempotency_key=digest([bad, patch, manifest, number]), task_id="task-1",
            task_digest="1" * 64, plan_digest="2" * 64, step_id="replay", base_sha=bad, attempt=1, fencing_token=1,
            principal=Principal(kind="service", id="investigator"), tool="run-tests", tool_version="1",
            capability=Capability.TEST_EXECUTE,
            arguments={"patch_digest": patch, "test_manifest_digest": manifest}, budget=BUDGET, issued_at=START,
            expires_at=END,
        )  # fmt: skip

    return request


class LocalExecutor:
    integration = Integration.MOCK

    def __init__(
        self, git: Git, roots: Sequence[str], scopes: Sequence[str] = (), cwd: str = "platform",
        flip: Callable[[int, str], str] | None = None, prefix: Sequence[str] = (),
    ) -> None:  # fmt: skip
        self.git, self.roots, self.scopes, self.cwd, self.flip = git, roots, tuple(scopes), cwd, flip
        self.prefix = tuple(prefix)
        self.folder = Path(tempfile.mkdtemp(prefix="gefi-replay-"))
        self.runs = 0

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)

    def cancel(self, request_id: str) -> None:
        raise NotImplementedError

    def _base(self, sha: str) -> Path:
        target = self.folder / sha
        if not target.is_dir():
            tree = {
                p: e for p, e in self.git.ls_tree(sha).items()
                if e[0] in ("100644", "100755") and (not self.scopes or p.startswith(self.scopes))
            }  # fmt: skip
            blobs = self.git.blobs(b for _, b in tree.values())
            for path, (_, blob) in tree.items():
                file = target / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(blobs[blob])
        return target

    def _one(self, tree: Path, test_id: str) -> str:
        path = ":".join(str(tree / r) for r in self.roots)
        env = {
            "PATH": os.environ["PATH"], "PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(self.folder),
        }  # fmt: skip
        command = [*self.prefix, sys.executable, "-m", "unittest", test_id]
        try:
            done = subprocess.run(command, cwd=tree / self.cwd, env=env, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return "failed"
        if "Ran 1 test" not in done.stderr or "unittest.loader._FailedTest" in done.stderr:
            return "not_run"
        return "passed" if done.returncode == 0 else "failed"

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult:
        self.runs += 1
        patch = blobs[str(request.arguments["patch_digest"])]
        manifest = TestManifest.model_validate_json(blobs[str(request.arguments["test_manifest_digest"])])
        started = time.monotonic()
        with tempfile.TemporaryDirectory(dir=self.folder) as work:
            tree = Path(work, "tree")
            shutil.copytree(self._base(request.base_sha), tree)
            applied = True
            if patch:
                command = ["git", "apply", "--whitespace=nowarn", "-"]
                applied = subprocess.run(command, cwd=tree, input=patch, capture_output=True).returncode == 0
            outcomes = {t: self._one(tree, t) if applied else "not_run" for t in manifest.test_ids}
        if self.flip:
            outcomes = {t: self.flip(self.runs, o) for t, o in outcomes.items()}
        report = TestReport.model_validate(
            {
                "tests": tuple(TestOutcome.model_validate({"test_id": t, "outcome": o}) for t, o in outcomes.items()),
                "toolchain": (ToolchainEntry(name="python", version=sys.version.split()[0]),),
                "isolation": Isolation(profile="local-process", network="unknown", enforced=False),
            }
        )
        good = set(outcomes.values()) == {"passed"}
        return ToolResult(
            request_id=request.request_id, request_digest=request.digest(),
            status="succeeded" if good else "failed",
            failure=None if good else FailureReason(code="tests_not_passed", message="Not every test passed."),
            output=report.to_wire(), usage=ResourceUsage(wall_ms=int(1000 * (time.monotonic() - started))),
            integration=self.integration, started_at=START, finished_at=START,
        )  # fmt: skip
