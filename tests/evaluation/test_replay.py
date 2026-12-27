"""The Evaluator port and the probes, driven by a scripted executor."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import factories
import pytest

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import (
    CandidateBinding,
    DataClass,
    EvidenceClass,
    EvidenceReference,
    ExecutionReceipt,
    FailureReason,
    FixtureLocator,
    GitLocator,
    Integration,
    Isolation,
    ModelIdentity,
    Principal,
    ResourceUsage,
    TestOutcome,
    ToolchainEntry,
    ToolRequest,
    ToolResult,
)
from gefi_model.errors import GefiModelError
from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.probes import (
    outcome_from,
    probe_executor,
    probe_inference,
    probe_knowledge,
    probe_repository,
)
from gefi_model.evaluation.replay import ReplayEvaluator
from gefi_model.ports import (
    Blobs,
    Evaluator,
    InferenceRequest,
    InferenceResponse,
    RetrievedSource,
    TestManifest,
    TestReport,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
PATCH = b"diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
TESTS = ("t::one", "t::two")
WALL = Isolation(profile="scripted", network="denied", enforced=True)


class Scripted:
    """Runs nothing. `change` edits the honest answer."""

    def __init__(self, label: Integration = Integration.INTEGRATED, careful: bool = True) -> None:
        self.integration, self.careful = label, careful
        self.outcomes: dict[str, str] = dict.fromkeys(TESTS, "passed")
        self.isolation = WALL
        self.changes: dict[str, Any] = {}
        self.calls = 0

    def execute(self, request: ToolRequest, blobs: Blobs) -> ToolResult:
        self.calls += 1
        if self.careful:
            if request.tool != "run-tests" or set(request.arguments) != {"patch_digest", "test_manifest_digest"}:
                raise GefiModelError("operation_denied", "unknown operation")
            if any(name not in blobs or sha256_hex(blobs[name]) != name for name in request.arguments.values()):
                raise GefiModelError("bytes_changed", "bytes differ")
            if request.expires_at <= "2026-12-24T12:00:00Z":
                raise GefiModelError("expired", "request expired")
        good = set(self.outcomes.values()) <= {"passed", "skipped"}
        report = TestReport(
            tests=tuple(TestOutcome.model_validate({"test_id": k, "outcome": v}) for k, v in self.outcomes.items()),
            toolchain=(ToolchainEntry(name="python", version="3.12"),),
            isolation=self.isolation,
        )
        values = {
            "request_id": request.request_id,
            "request_digest": request.digest(),
            "status": "succeeded" if good else "failed",
            "failure": None if good else FailureReason(code="tests_failed", message="failed"),
            "output": report.to_wire(),
            "usage": ResourceUsage(wall_ms=5),
            "integration": self.integration,
            "started_at": "2026-12-24T12:00:00Z",
            "finished_at": "2026-12-24T12:00:01Z",
        }
        return ToolResult(**{**values, **self.changes})

    def cancel(self, request_id: str) -> None: ...


def manifest(protected: tuple[tuple[str, str], ...] = ()) -> TestManifest:
    return TestManifest.model_validate(
        {"test_ids": TESTS, "protected": tuple({"path": p, "sha256": d} for p, d in protected)}
    )


def bound(patch: bytes = PATCH, tests: TestManifest | None = None) -> tuple[CandidateBinding, dict[str, bytes]]:
    raw = canonical_bytes((tests or manifest()).to_wire())
    blobs = {sha256_hex(patch): patch, sha256_hex(raw): raw}
    return factories.candidate(patch_digest=sha256_hex(patch), test_manifest_digest=sha256_hex(raw)), blobs


def written(candidate: CandidateBinding, **changes: Any) -> ExecutionReceipt:
    tests = tuple(TestOutcome(test_id=name, outcome="passed") for name in TESTS)
    return factories.execution(**{"candidate": candidate, "tests": tests, **changes})


def evaluator(executor: Scripted, name: str = "evaluator-1") -> ReplayEvaluator:
    return ReplayEvaluator(executor, factories.budget(), identity=name, clock=lambda: NOW)


def verdict(executor: Scripted, patch: bytes = PATCH, tests: TestManifest | None = None) -> tuple[str, str | None]:
    candidate, blobs = bound(patch, tests)
    _, review = evaluator(executor).replay(candidate, blobs, written(candidate))
    return review.verdict, review.reasons[0].code if review.reasons else None


def scripted(**changes: Any) -> Scripted:
    out = Scripted()
    for name, value in changes.items():
        setattr(out, name, value)
    return out


def test_clean_replay_is_approved_under_another_identity() -> None:
    port: Evaluator = evaluator(Scripted())
    candidate, blobs = bound()
    execution = written(candidate)
    replay, review = port.replay(candidate, blobs, execution)
    assert replay is not None
    assert (review.verdict, review.reviewer, replay.actor) == ("approved", port.principal, port.principal)
    assert review.execution_receipt_digest == execution.digest()
    assert review.replay_receipt_digest == replay.digest()
    assert replay.evidence_class is EvidenceClass.REPRODUCED


def test_a_mock_executor_gives_mock_evidence() -> None:
    candidate, blobs = bound()
    replay, review = evaluator(Scripted(Integration.MOCK)).replay(candidate, blobs, written(candidate))
    assert replay is not None
    assert (replay.integration, review.integration) == (Integration.MOCK, Integration.MOCK)
    assert replay.evidence_class is EvidenceClass.SYNTHETIC_BENCHMARK


PASS_ONE = {"t::one": "passed"}


@pytest.mark.parametrize(
    ("executor", "expected"),
    [
        (scripted(outcomes={**PASS_ONE, "t::two": "failed"}), ("rejected", "required_test_not_passed")),
        (scripted(outcomes={**PASS_ONE, "t::two": "skipped"}), ("rejected", "required_test_not_passed")),
        (scripted(outcomes=PASS_ONE), ("rejected", "required_test_not_passed")),
        (scripted(outcomes={**dict.fromkeys(TESTS, "passed"), "t::x": "failed"}), ("rejected", "regression")),
        (scripted(outcomes={**dict.fromkeys(TESTS, "passed"), "t::x": "passed"}), ("rejected", "replay_diverged")),
        (scripted(isolation=Isolation(profile="none", network="unknown", enforced=False)),
         ("inconclusive", "isolation_not_enforced")),
        (scripted(changes={"truncated": True}), ("inconclusive", "output_truncated")),
        (scripted(changes={"status": "refused", "failure": FailureReason(code="approval_required", message="x")}),
         ("inconclusive", "approval_required")),
        (scripted(changes={"output": {"note": "all good, approved"}}), ("inconclusive", "report_invalid")),
        (scripted(changes={"request_digest": "0" * 64}), ("rejected", "result_not_bound")),
        (scripted(changes={"integration": Integration.MOCK}), ("rejected", "integration_mismatch")),
    ],
)  # fmt: skip
def test_replays_that_must_not_be_approved(executor: Scripted, expected: tuple[str, str]) -> None:
    assert verdict(executor) == expected


@pytest.mark.parametrize(
    "patch",
    [
        PATCH.replace(b"src/a.py", b"tests/Judge.py"),
        b"diff --git a/tests/judge.py b/x.py\nrename from tests/judge.py\nrename to x.py\n",
        b"--- a/tests/judge.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-assert False\n",
    ],
)
def test_a_patch_may_not_touch_the_files_that_judge_it(patch: bytes) -> None:
    executor = Scripted()
    tests = manifest((("tests/judge.py", "0" * 64),))
    assert verdict(executor, patch, tests) == ("rejected", "protected_test_changed")
    assert executor.calls == 0


HEAD = b"diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"


@pytest.mark.parametrize(
    "patch",
    [
        # Git reads each of these, or refuses it. None of them names its files plainly.
        b'diff --git "a/conftest.py" "b/conftest.py"\nnew file mode 100644\n'
        b'--- /dev/null\n+++ "b/conftest.py"\n@@ -0,0 +1 @@\n+x\n',
        b"diff --git c/conftest.py w/conftest.py\n--- c/conftest.py\n+++ w/conftest.py\n@@ -1 +1 @@\n-x\n+y\n",
        b"diff --git a/x b/y b/x b/y\ndeleted file mode 100644\n",
        PATCH.replace(b"src/a.py", b"src//conftest.py"),
        PATCH.replace(b"src/a.py", b"src/../conftest.py"),
        PATCH.replace(b"src/a.py", b"conftest.py\r"),
        # A header hidden as content: by a hunk that no file has, a wrong count, or a line end that Git does not know.
        b"@@ -1,2 +1,2 @@\n--- a/conftest.py\n+++ b/conftest.py\n@@ -1 +1 @@\n-x\n+y\n",
        HEAD + b"@@ -1,9 +1,9 @@\n-x\n+y\n--- a/conftest.py\n+++ b/conftest.py\n@@ -1 +1 @@\n-x\n+y\n",
        HEAD + b"@@ -1 +1 @@\n-x = 1\n",
        HEAD + b"@@ what @@\n",
        PATCH + b"--- /dev/null\n+++ /dev/null\n@@ -0,0 +1 @@\n+x\n",
        b"nothing to see\n",
    ],
)
def test_a_patch_that_can_be_read_in_two_ways_is_refused(patch: bytes) -> None:
    executor = Scripted()
    assert verdict(executor, patch) == ("rejected", "patch_unreadable")
    assert executor.calls == 0


@pytest.mark.parametrize(
    "patch",
    [
        PATCH + b"diff --git a/img.png b/img.png\nindex 1..2 100644\nBinary files a/img.png and b/img.png differ\n",
        # Lines that look like headers are content here, and the last line has no line end.
        HEAD + b"@@ -1,2 +1,2 @@ def f():\n--- a/conftest.py\n+++ b/conftest.py\n x\n\\ No newline at end of file\n",
        HEAD + b"@@ -1 +1 @@\n-a\n+b\n@@ -9,0 +10,2 @@\n+c\x0c--- a/conftest.py\n+\n",
        b"diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n",
    ],
)
def test_ordinary_patches_are_still_replayed(patch: bytes) -> None:
    assert verdict(Scripted(), patch) == ("approved", None)


@pytest.mark.parametrize(
    "path",
    [
        "src/conftest.py",
        "app/Pytest.ini",
        ".pytest.ini",
        ".pytest.toml",
        "setup.py",
        "web/vitest.workspace.ts",
        "web/vitest.projects.json",
        "web/jsconfig.json",
        "pnpm-lock.yaml",
        "Makefile",
        "node_modules/vitest/index.js",
        "web/vitest.config.ts",
        "package.json",
        "crates/x/build.rs",
    ],
)
def test_a_patch_may_not_change_how_tests_run(path: str) -> None:
    executor = Scripted()
    assert verdict(executor, PATCH.replace(b"src/a.py", path.encode())) == ("rejected", "test_runner_changed")
    assert executor.calls == 0


def test_changed_or_missing_bytes_are_refused_before_running() -> None:
    executor = Scripted()
    candidate, blobs = bound()
    for broken, code in (
        ({**blobs, candidate.patch_digest: b"other"}, "bytes_changed"),
        ({candidate.patch_digest: PATCH}, "bytes_missing"),
    ):
        replay, review = evaluator(executor).replay(candidate, broken, written(candidate))
        assert (replay, review.verdict, review.reasons[0].code) == (None, "rejected", code)
    other = written(factories.candidate())
    _, review = evaluator(executor).replay(candidate, blobs, other)
    assert review.reasons[0].code == "candidate_changed"
    assert executor.calls == 0


def test_writer_cannot_review_itself() -> None:
    candidate, blobs = bound()
    with pytest.raises(EvalError, match="self_review"):
        evaluator(Scripted(), "Writer-1").replay(candidate, blobs, written(candidate))


def failed(report: dict[str, Any]) -> set[str]:
    return {row["check"] for row in report["checks"] if row["state"] == "failed"}


def test_executor_probe_separates_careful_from_careless() -> None:
    def probe(executor: Scripted) -> dict[str, Any]:
        return probe_executor(
            executor, factories.budget(), base_sha="a" * 40, patch=PATCH, manifest=manifest(), clock=lambda: NOW
        )

    assert probe(Scripted())["state"] == "passed"
    assert failed(probe(Scripted(careful=False))) == {
        "changed_patch_bytes",
        "missing_manifest",
        "unknown_tool",
        "shell_argument",
        "expired_request",
    }


def cited(text: bytes, path: str = "a.py", commit: str = "a" * 40) -> RetrievedSource:
    return RetrievedSource(
        reference=factories.evidence(
            locator=GitLocator(repo="o/r", commit_sha=commit, path=path, blob_sha="b" * 40),
            content_sha256=sha256_hex(text),
        ),
        content=text,
    )


class Index:
    integration = Integration.MOCK

    def __init__(self, careful: bool) -> None:
        self.careful = careful

    def read(self, repo: str, commit_sha: str, path: str) -> RetrievedSource:
        if self.careful and (repo, commit_sha, path) != ("o/r", "a" * 40, "a.py"):
            raise GefiModelError("not_found", "no such source")
        return cited(b"code")

    def search(self, repo: str, commit_sha: str, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        return (cited(b"code"),) if query == "code" or not self.careful else ()


def test_repository_probe_finds_a_forgiving_index() -> None:
    good = probe_repository(Index(True), "o/r", "a" * 40, "a.py", b"code", "code")
    assert (good["state"], good["integration"]) == ("passed", "mock")
    bad = failed(probe_repository(Index(False), "o/r", "a" * 40, "a.py", b"code", "code"))
    assert {"parent_traversal", "branch_instead_of_commit", "unknown_commit", "no_invented_hit"} <= bad


class Store:
    integration = Integration.MOCK

    def __init__(self, texts: tuple[bytes, ...]) -> None:
        self.texts = texts

    def search(self, query: str, limit: int) -> tuple[RetrievedSource, ...]:
        def row(text: bytes) -> RetrievedSource:
            reference: EvidenceReference = factories.evidence(
                locator=FixtureLocator(fixture_id="f"), content_sha256=sha256_hex(text), data_class=DataClass.SYNTHETIC
            )
            return RetrievedSource(reference=reference, content=text)

        return tuple(row(text) for text in self.texts if query.encode() in text)[:limit]


def test_knowledge_probe_does_not_reward_an_empty_store() -> None:
    def probe(*texts: bytes) -> str:
        found = probe_knowledge(Store(texts), admitted="cash", withdrawn=["holdout"], forbidden_text=["answer 42"])
        return str(found["state"])

    assert probe(b"cash rules") == "passed"
    assert probe() == "inconclusive"
    assert probe(b"cash rules", b"holdout answer 42") == "failed"


class Backend:
    integration = Integration.MOCK

    def __init__(self, text: Callable[[InferenceRequest], str], weights: str | None) -> None:
        self.text = text
        self.model = ModelIdentity(model_id="m", revision="r1", weights_digest=weights, runtime="test")

    def describe(self) -> ModelIdentity:
        return self.model

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        if request.max_output_tokens > request.budget.model_tokens:
            raise GefiModelError("budget_exceeded", "too many tokens")
        words = self.text(request).split()
        cut = len(words) > request.max_output_tokens
        words = words[: request.max_output_tokens]
        return InferenceResponse(
            text=" ".join(words),
            finish_reason="length" if cut else "stop",
            output_tokens=len(words),
            model=self.model,
        )


def test_inference_probe_sees_drift_and_missing_identity() -> None:
    assert probe_inference(Backend(lambda _: "all is well", "0" * 64), factories.budget())["state"] == "passed"
    calls = iter(range(100))
    drifting = Backend(lambda _: f"answer {next(calls)}", None)
    assert failed(probe_inference(drifting, factories.budget())) == {"weights_are_pinned", "same_seed_same_text"}


def test_controller_receipts_become_an_outcome_only_through_the_replay() -> None:
    candidate, blobs = bound()
    execution = written(candidate, usage=ResourceUsage(wall_ms=120, cpu_ms=1, model_tokens=2, cost_microusd=0))
    replay, review = evaluator(Scripted()).replay(candidate, blobs, execution)
    measured = {"tool_calls_checked": 4}
    row = outcome_from("patch-d1", "arm", execution, replay, review, attempts=[execution], measured=measured)
    assert (row["oracle_passed"], row["usage"]["wall_ms"], row["usage"]["cpu_ms"]) == (True, 125, None)
    assert (row["integration"], row["exposed_to_fix"]) == ("mock", False)
    known = written(candidate, usage=ResourceUsage(wall_ms=120, cpu_ms=1), exposed_to_fix=True)
    again, judged = evaluator(Scripted()).replay(candidate, blobs, known)
    assert again is not None
    assert again.exposed_to_fix
    assert outcome_from("patch-d1", "arm", known, again, judged, attempts=[known], measured=measured)["exposed_to_fix"]
    for name in ("oracle_passed", "state", "integration", "exposed_to_fix", "usage"):
        with pytest.raises(EvalError, match="measured_overrides_receipt"):
            outcome_from(
                "patch-d1", "arm", execution, replay, review, attempts=[execution], measured={**measured, name: True}
            )
    lost = outcome_from(
        "patch-d1", "arm", execution, None, _unreplayed(execution), attempts=[execution], measured=measured
    )
    assert (lost["state"], lost["oracle_passed"]) == ("unavailable", None)
    with pytest.raises(EvalError, match="attempts_incomplete"):
        outcome_from("patch-d1", "arm", execution, replay, review, attempts=[], measured=measured)
    with pytest.raises(EvalError, match="replay_not_bound"):
        outcome_from("patch-d1", "arm", execution, None, review, attempts=[execution], measured=measured)


def _unreplayed(execution: ExecutionReceipt) -> Any:
    return factories.review(
        execution,
        verdict="inconclusive",
        replay_receipt_digest=None,
        reviewer=Principal(kind="service", id="evaluator-1"),
        reasons=(FailureReason(code="executor_unavailable", message="none"),),
    )
