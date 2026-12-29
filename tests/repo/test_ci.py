"""CI evidence (#15): binding, sanitizing, classification and tracing, on invented bundles only."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest
from repo.ci_cases import ANSWERS, ARCHIVES, CANARY, HEAD, IDS, REPO, RecordedBridge, receipt, record
from repo.product import CALC, CALC_TEST
from repo.support import GEFI, ROOT, needs_gefi

from gefi_model.adapters.ci import github, logs
from gefi_model.adapters.ci.contracts import CiExplanation
from gefi_model.adapters.ci.evidence import EvidenceError, EvidenceStore
from gefi_model.adapters.ci.explain import explain
from gefi_model.adapters.ci.replay import command
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.upstream.bridge import Bridge
from gefi_model.canonical import digest
from gefi_model.cli import main

SECOND: dict[str, Any] = {"run_attempt": 2, "job_id": 902}


def _key(name: str) -> str:
    """The recorded answer for this archive as the first attempt of the TypeScript lane."""
    made = receipt(ARCHIVES[name])
    expected = {
        "repository": REPO, "sha": made.tested_sha, "run_id": "101", "run_attempt": 1, "job": "typescript",
        "job_id": "901",
    }  # fmt: skip
    return digest([hashlib.sha256(ARCHIVES[name]).hexdigest(), expected, {}])


class Ci:
    def __init__(self, folder: Path) -> None:
        self.folder, self.store, self.bridge = folder, EvidenceStore(folder), RecordedBridge()

    def add(self, name: str, ids: dict[str, list[str]] | None = None, **changes: Any) -> dict[str, Any]:
        file = self.folder / f"{name}.zip"
        file.write_bytes(ARCHIVES[name])
        return self.store.add(receipt(ARCHIVES[name], **changes), file, self.bridge, ids)

    def explain(self, name: str, ids: dict[str, list[str]] | None = None, **changes: Any) -> CiExplanation:
        done = self.add(name, ids, **changes)["record"]
        return explain(done, self.store.attempts(done))


@pytest.fixture
def ci(tmp_path: Path) -> Ci:
    return Ci(tmp_path)


@needs_gefi
def test_recorded_answers_are_what_the_pinned_verifier_says(tmp_path: Path) -> None:
    lock = json.loads((ROOT / "contracts/gefi-lock.json").read_bytes())
    assert record(Bridge(GEFI, lock, tmp_path / "cache"), tmp_path) == json.loads(ANSWERS.read_bytes())


# -- one outcome for each kind of result ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "changes", "outcome", "confidence", "reason"),
    [
        ("code", {}, "code_failure", "likely", "test_failed"),
        ("compile", {}, "code_failure", "likely", "compile_error"),
        ("tool", {}, "infrastructure_failure", "likely", "tool_missing"),
        ("network", {}, "infrastructure_failure", "possible", "environment_message"),
        ("timeout", {}, "unsupported", "possible", "command_timed_out"),
        ("unexplained", {}, "unsupported", "possible", "no_named_failure"),
        ("tests-skipped", {}, "skipped", "supported", "tests_skipped"),
        ("not-run", {}, "skipped", "supported", "check_not_run"),
        ("passed", {"conclusion": "success"}, "passed", "supported", "all_expected_checks_passed"),
        ("passed-but-incomplete", {"conclusion": "success"}, "missing_evidence", "supported", None),
        ("code", {"conclusion": "cancelled"}, "cancelled", "supported", "job_cancelled"),
        ("partial", {}, "missing_evidence", "supported", "evidence_incomplete"),
        ("no-manifest", {}, "missing_evidence", "supported", "evidence_incomplete"),
        ("altered", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("unlisted", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("broken-manifest", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("unsafe-name", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("not-an-archive", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("duplicate-key", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("wrong-commit", {}, "rejected_evidence", "supported", "attribution_blocked"),
        ("wrong-job", {}, "rejected_evidence", "supported", "attribution_blocked"),
    ],
)
def test_outcomes(
    ci: Ci, name: str, changes: dict[str, Any], outcome: str, confidence: str, reason: str | None
) -> None:
    result = ci.explain(name, **changes)
    assert (result.outcome, result.confidence) == (outcome, confidence)
    assert reason is None or reason in [d.reason for d in result.diagnoses]
    assert result.integration == "mock"
    if result.evidence != "verified":
        assert result.first_failure is None
        assert "Every test result of this attempt is unknown." in result.unknowns


@pytest.mark.parametrize(
    ("changes", "outcome", "confidence"),
    [
        ({"conclusion": "success"}, "missing_evidence", "supported"),
        ({"conclusion": "cancelled"}, "cancelled", "supported"),
        ({"conclusion": "skipped"}, "skipped", "supported"),
        ({"conclusion": "startup_failure"}, "infrastructure_failure", "supported"),
        ({"conclusion": "timed_out"}, "infrastructure_failure", "possible"),
        ({"failed_phase": "setup"}, "infrastructure_failure", "possible"),
        ({"failed_phase": "lane"}, "missing_evidence", "supported"),
    ],
)
def test_a_job_without_an_artifact_never_passes(ci: Ci, changes: dict[str, Any], outcome: str, confidence: str) -> None:
    done = ci.store.add(receipt(None, **changes), None, ci.bridge)["record"]
    result = explain(done)
    assert (result.outcome, result.confidence, result.evidence) == (outcome, confidence, "absent")


def test_expired_artifacts(ci: Ci) -> None:
    gone = receipt(ARCHIVES["code"], artifact_state="expired")
    assert explain(ci.store.add(gone, None, ci.bridge)["record"]).outcome == "expired_evidence"
    late = receipt(ARCHIVES["code"], run_id=555, observed_at="2027-02-01T00:00:00Z")
    assert explain(ci.store.add(late, None, ci.bridge)["record"]).outcome == "expired_evidence"


# -- reruns ----------------------------------------------------------------------------------------------------------


def test_flaky_needs_a_pass_and_a_failure_on_the_same_bytes(ci: Ci) -> None:
    ci.add("rerun-passes", conclusion="success", **SECOND)
    assert ci.explain("code").outcome == "flaky"
    second = ci.store.get(REPO, 101, 2, "typescript")
    result = explain(second, ci.store.attempts(second))
    assert result.outcome == "passed"
    assert [d.outcome for d in result.diagnoses] == ["flaky", "passed"]


def test_a_pass_on_other_bytes_is_not_a_flake(ci: Ci) -> None:
    ci.add("rerun-other-source", conclusion="success", **SECOND)
    assert ci.explain("code").outcome == "code_failure"


def test_a_pass_from_another_workflow_revision_is_not_a_flake(ci: Ci) -> None:
    other = ci.add("rerun-passes", conclusion="success", workflow_sha="b" * 40, **SECOND)["record"]
    failed = ci.add("code")["record"]
    assert ci.store.attempts(failed) == []
    assert explain(failed, [other]).outcome == "code_failure"


def test_the_same_failure_twice_is_supported(ci: Ci) -> None:
    ci.add("code-again", **SECOND)
    result = ci.explain("code")
    assert (result.outcome, result.confidence) == ("code_failure", "supported")


def test_a_rerun_without_evidence_changes_nothing(ci: Ci) -> None:
    ci.store.add(receipt(None, conclusion="success", **SECOND), None, ci.bridge)
    assert ci.explain("code").confidence == "likely"


# -- attribution -----------------------------------------------------------------------------------------------------


def test_reimport_is_idempotent(ci: Ci) -> None:
    first = ci.add("code")
    files = sorted(ci.store.root.rglob("*"))
    again = ci.add("code", observed_at="2026-12-25T12:00:00Z")
    assert (first["status"], again["status"]) == ("imported", "duplicate")
    assert first["record"] == again["record"]
    assert sorted(ci.store.root.rglob("*")) == files


@pytest.mark.parametrize("changes", [{"run_id": 102}, {"run_attempt": 2}, {"lane": "python"}])
def test_a_swapped_run_attempt_or_job_blocks_attribution(ci: Ci, changes: dict[str, Any]) -> None:
    result = ci.explain("code", **changes)
    assert (result.outcome, result.first_failure) == ("rejected_evidence", None)
    assert any(f.startswith("attribution_mismatch") for f in result.evidence_findings)


def test_bytes_that_do_not_match_githubs_digest_are_never_opened(ci: Ci, tmp_path: Path) -> None:
    file = tmp_path / "other.zip"
    file.write_bytes(ARCHIVES["passed"])
    done = ci.store.add(receipt(ARCHIVES["code"]), file, ci.bridge)["record"]  # nothing was recorded for this pair
    assert done["evidence"]["findings"] == [{"code": "archive_digest_mismatch"}]


def test_a_second_result_for_the_same_attempt_is_refused(ci: Ci) -> None:
    ci.add("code")
    with pytest.raises(EvidenceError, match="ci_artifact_conflict"):
        ci.add("passed", conclusion="success")
    other = {"id": 1, "name": "x", "sha256": receipt(ARCHIVES["passed"]).artifact.sha256}  # type: ignore[union-attr]
    with pytest.raises(EvidenceError, match="ci_import_conflict"):
        ci.add("passed", artifact={**other, "expires_at": "2026-12-31T12:00:00Z"})


def test_evidence_can_arrive_after_the_receipt_and_outlives_the_artifact(ci: Ci) -> None:
    ci.store.add(receipt(None), None, ci.bridge)
    assert ci.add("code")["status"] == "imported"
    kept = ci.store.add(receipt(ARCHIVES["code"], artifact_state="expired"), None, ci.bridge)
    assert (kept["status"], kept["record"]["evidence"]["state"]) == ("duplicate", "verified")


def test_a_damaged_record_is_refused(ci: Ci) -> None:
    ci.add("code")
    file = next((ci.store.root / "records").iterdir())
    file.write_text(file.read_text().replace("likely", "x").replace("runway", "runwax"))
    with pytest.raises(EvidenceError, match="ci_record_corrupt"):
        ci.store.get(REPO, 101, 1, "typescript")


def test_a_pull_request_receipt_cannot_claim_the_head_was_tested() -> None:
    with pytest.raises(ValueError, match="merge commit"):
        receipt(None, tested_sha=HEAD)
    with pytest.raises(ValueError, match="own head"):
        receipt(None, event="push")


# -- conflicts and unknowns ------------------------------------------------------------------------------------------


def test_job_and_report_that_disagree_are_both_kept(ci: Ci) -> None:
    result = ci.explain("code", conclusion="success")
    assert (result.outcome, len(result.conflicts)) == ("unsupported", 1)
    assert {"code_failure", "unsupported"} == {d.outcome for d in result.diagnoses}
    assert result.first_failure is not None


def test_a_failure_after_a_green_lane_is_a_conflict(ci: Ci) -> None:
    result = ci.explain("passed", failed_phase="after")
    assert result.outcome == "unsupported"
    assert "after the lane" in result.conflicts[0]


def test_a_missing_assertion_is_unknown_never_passed(ci: Ci) -> None:
    result = ci.explain("assertions", {"typescript-calc": [*IDS, "ga1:" + "0" * 32]})
    summary = result.assertions[0]
    assert (summary.passed, summary.failed, summary.skipped, summary.unknown) == (1, 1, 1, 1)
    assert any("unknown, not passed" in u for u in result.unknowns)


def test_assertions_of_another_attempt_are_ignored(ci: Ci) -> None:
    result = ci.explain("foreign-assertions")
    assert (result.assertions[0].binding, result.assertions[0].passed) == ("rejected", 0)


def test_a_green_lane_with_a_gap_is_no_pass(ci: Ci) -> None:
    whole = ci.add("passed", conclusion="success")["record"]
    assert explain(whole).outcome == "passed"

    def with_(**change: Any) -> dict[str, Any]:
        return {**whole, "evidence": {**whole["evidence"], **change}}

    loose = [{"group": "calc", "path": "a.json", "binding": "rejected", "counts": {}}]
    late = {**whole, "receipt": {**whole["receipt"], "conclusion": "action_required"}}
    for changed, reason in (
        (with_(checks=[]), "no_check_recorded"),
        (with_(assertions=loose), "results_not_bound"),
        (late, "job_not_successful"),
    ):
        found = explain(changed)
        assert (found.outcome, found.diagnoses[-1].reason) == ("missing_evidence", reason)


def test_without_assertions_no_per_test_claim_is_made(ci: Ci) -> None:
    assert any("Per-test outcomes are unknown" in u for u in ci.explain("code").unknowns)


def test_the_first_supported_failure_is_not_one_that_only_waited(ci: Ci) -> None:
    result = ci.explain("waiting", lane="contracts")
    assert result.first_failure is not None
    assert result.first_failure.check == "verifier-build"
    assert result.outcome == "code_failure"


# -- untrusted text --------------------------------------------------------------------------------------------------


def test_a_secret_is_nowhere_in_the_store_or_the_answer(ci: Ci) -> None:
    result = ci.explain("secret")
    assert CANARY not in result.canonical().decode()
    assert result.first_failure is not None
    assert "[REDACTED:github_token]" in str(result.first_failure.message)
    assert not any(CANARY.encode() in p.read_bytes() for p in ci.store.root.rglob("*") if p.is_file())


def test_text_aimed_at_an_agent_is_withheld(ci: Ci) -> None:
    site = ci.explain("injection").first_failure
    assert site is not None
    assert (site.message, site.message_warning) == (None, "instruction_like_text")


def test_run_specific_numbers_do_not_change_the_fingerprint(ci: Ci) -> None:
    first = ci.add("multiline")["record"]["evidence"]["checks"][0]
    second = ci.add("multiline-other-run", **SECOND)["record"]["evidence"]["checks"][0]
    assert first["message"] != second["message"]
    assert first["fingerprint"] == second["fingerprint"]


def test_what_the_upstream_fingerprint_can_and_cannot_tell_apart() -> None:
    answers = json.loads(ANSWERS.read_bytes())
    prints = {}
    for name in ("code", "compile", "network", "tool", "unexplained", "timeout"):
        prints[name] = next(c["fingerprint"] for c in answers[_key(name)]["checks"] if c["fingerprint"])
    assert prints["unexplained"] == prints["timeout"]  # exit codes 3 and 124 are both "<n>" after normalization
    assert len(set(prints.values())) == 5


# -- tracing ---------------------------------------------------------------------------------------------------------


def traced(ci: Ci, index: Index, name: str, **changes: Any) -> CiExplanation:
    done = copy.deepcopy(ci.add(name, **changes)["record"])
    done["receipt"]["tested_sha"] = index.commit
    return explain(done, (), index)


def test_a_failure_is_traced_to_the_code_it_calls(ci: Ci, product: Index) -> None:
    result = traced(ci, product, "code")
    assert result.affected[0].path == CALC_TEST
    assert (CALC, "cashRunway") in {(a.path, a.symbol) for a in result.affected}
    assert result.next_command is not None
    assert result.next_command.argv == ("pnpm", "--filter", "@gefi/calc", "exec", "vitest", "run", "src/runway.test.ts")


def test_a_compiler_error_is_traced_to_its_symbol(ci: Ci, product: Index) -> None:
    result = traced(ci, product, "compile")
    assert result.first_failure is not None
    assert result.first_failure.symbol == "cashRunway"
    assert result.first_failure.source is not None
    assert result.next_command is not None
    assert result.next_command.argv == ("pnpm", "typecheck")


def test_a_python_failure_gives_a_single_test_command(ci: Ci, product: Index) -> None:
    result = traced(ci, product, "python", lane="python", job_id=903)
    assert result.next_command is not None
    assert result.next_command.argv[-1] == "test_sums.SumTests.test_total"
    assert result.next_command.scope == "test"
    assert result.next_command.environment["PYTHONPATH"].startswith("ci/tests:ci:")


def test_an_index_of_another_commit_is_not_used(ci: Ci, product: Index) -> None:
    result = explain(ci.add("code")["record"], (), product)
    assert result.affected == ()
    assert any("No index of the tested commit" in u for u in result.unknowns)


def test_the_job_must_exist_in_the_workflow_revision(ci: Ci, product: Index) -> None:
    done = copy.deepcopy(ci.add("rust", lane="rust", job_id=904, conclusion="success")["record"])
    done["receipt"]["workflow_sha"] = product.commit
    assert any(u.startswith("workflow_job_unknown") for u in explain(done, (), product).unknowns)


@pytest.mark.parametrize(
    ("test_id", "file"),
    [
        ("test_sums.SumTests.test_total; rm -rf /", None),
        ("test_sums.SumTests.nonexistent", "platform/ci/tests/test_sums.py"),
        ("-c.import", "../../etc/passwd"),
        ("$(id)", "platform/ci/tests/$(id).py"),
    ],
)
def test_artifact_text_never_becomes_a_command(product: Index, test_id: str, file: str | None) -> None:
    made = command(product, "python", "python-ci-tests", test_id, file)
    assert made is not None
    assert made.argv in (("python3", "ci/run.py", "python"), ("python3", "-m", "unittest", "-v", "test_sums"))


def test_an_unknown_lane_has_no_command() -> None:
    assert command(None, "lane; id", "x", None, None) is None


# -- GitHub documents ------------------------------------------------------------------------------------------------

WORKFLOW = """name: CI
jobs:
  typescript:
    name: Platform / TypeScript
    steps:
      - uses: actions/checkout@v4
      - name: Install
        run: pnpm install
      - name: Tests
        run: python ci/run.py typescript
"""
RUN = {
    "id": 101, "run_attempt": 1, "event": "pull_request", "head_sha": HEAD, "path": ".github/workflows/ci.yml@refs/x",
    "repository": {"full_name": REPO},
}  # fmt: skip
JOB = {
    "id": 901, "run_id": 101, "run_attempt": 1, "name": "Platform / TypeScript", "conclusion": "failure",
    "steps": [
        {"number": 2, "name": "Install", "conclusion": "failure"},
        {"number": 1, "name": "Run actions/checkout@v4", "conclusion": "success"},
        {"number": 3, "name": "Tests", "conclusion": "skipped"},
    ],
}  # fmt: skip
ARTIFACT = {
    "id": 7, "name": "platform-intelligence-typescript-attempt-1", "digest": "sha256:" + "f" * 64, "expired": False,
    "expires_at": "2026-12-31T12:00:00Z", "workflow_run": {"id": 101},
}  # fmt: skip


def made(run: dict[str, Any] = RUN, job: dict[str, Any] = JOB, artifacts: Any = (ARTIFACT,)) -> Any:
    return github.receipt(
        run, job, list(artifacts), lane="typescript", tested_sha="b" * 40, workflow=WORKFLOW, workflow_sha="c" * 40,
        observed_at="2026-12-24T12:00:00Z", integration="mock",
    )  # fmt: skip


def test_receipt_from_github_documents() -> None:
    result = made()
    assert (result.failed_phase, result.artifact_state, result.lane) == ("setup", "available", "typescript")
    assert made(artifacts=()).artifact_state == "absent"
    assert made(artifacts=[{**ARTIFACT, "expired": True}]).artifact_state == "expired"
    assert made(artifacts=[{**ARTIFACT, "workflow_run": {"id": 9}}]).artifact_state == "absent"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"job": {**JOB, "run_id": 5}}, "job_of_another_run"),
        ({"job": {**JOB, "run_attempt": 2}}, "job_of_another_run"),
        ({"job": {**JOB, "name": "Platform / Required"}}, "job_name_mismatch"),
        ({"artifacts": [ARTIFACT, {**ARTIFACT, "id": 8}]}, "artifact_ambiguous"),
        ({"artifacts": [{**ARTIFACT, "digest": None}]}, "artifact_digest_missing"),
    ],
)
def test_documents_that_do_not_belong_together(changes: dict[str, Any], code: str) -> None:
    with pytest.raises(github.ReceiptError, match=code):
        made(**changes)


# -- no way to reach a required check --------------------------------------------------------------------------------


def test_the_ci_package_cannot_write_to_github_or_run_a_command(ci: Ci) -> None:
    allowed = {"gefi_model", "pydantic", "__future__", "typing", "collections", "pathlib", "contextlib"}
    allowed |= {"re", "json", "os", "hashlib", "tempfile", "fcntl", "posixpath", "dataclasses"}
    for file in (ROOT / "src/gefi_model/adapters/ci").glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert {n.split(".")[0] for n in names} <= allowed, file
    assert ci.explain("passed", conclusion="success").authority == "informational"
    with pytest.raises(ValueError, match="informational"):
        CiExplanation.model_validate({**ci.explain("passed", conclusion="success").model_dump(), "authority": "gate"})


@needs_gefi
def test_commands_end_to_end_with_the_real_workflow_and_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = json.loads((ROOT / "contracts/gefi-lock.json").read_bytes())["base"]["commit"]
    monkeypatch.setenv("GEFI_MODEL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GEFI_MODEL_PRODUCT_REPO", GEFI)
    archive = tmp_path / "a.zip"
    archive.write_bytes(ARCHIVES["code"])
    sha = hashlib.sha256(ARCHIVES["code"]).hexdigest()
    steps = [{"number": 9, "name": "Counted tests, typecheck, lint and production build", "conclusion": "failure"}]
    documents = {
        "run": {**RUN, "path": ".github/workflows/platform-ci.yml"},
        "job": {**JOB, "steps": steps},
        "artifacts": {"artifacts": [{**ARTIFACT, "digest": f"sha256:{sha}"}]},
    }
    for name, document in documents.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(document))
    saved = [x for n in documents for x in (f"--{n}", str(tmp_path / f"{n}.json"))]
    pins = ["--tested-sha", "b" * 40, "--workflow-sha", base, "--observed-at", "2026-12-24T12:00:00Z"]
    assert main(["ci-receipt", *saved, "--lane", "typescript", *pins, "--synthetic"]) == 0
    (tmp_path / "receipt.json").write_text(capsys.readouterr().out)
    lock = str(ROOT / "contracts/gefi-lock.json")
    assert main(["ci-import", str(tmp_path / "receipt.json"), "--artifact", str(archive), "--lock", lock]) == 0
    assert json.loads(capsys.readouterr().out)["evidence"] == "verified"
    assert main(["explain-run", "101", "--lane", "typescript"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["outcome"], result["run"]["workflow_sha"], result["integration"]) == ("code_failure", base, "mock")
    assert not any("workflow" in u for u in result["unknowns"])


def test_the_end_of_a_vitest_line_is_read_piece_by_piece() -> None:
    path = "src/a.test.ts"
    for tail, title in (
        ("", ""), (" 12ms", ""), (" (2 tests | 1 failed) 12 ms", ""), (f" [ {path} ]", ""),
        (" > adds up", "adds up"), (" > a > b 7ms", "a > b"), (" > adds (retry x2) 7ms", "adds"),
        (" > in 7 ms order", "in 7 ms order"), (" > f(x)", "f(x)"),
    ):  # fmt: skip
        for start in (" FAIL  ", " \u00d7 ", " FAIL  |web| "):
            (found,) = logs.extract(f"{start}{path}{tail}\n".encode())["failures"]
            assert (found["path"], found["test_id"]) == (path, f"{path} > {title}" if title else path)
    assert logs.extract(b" FAIL  src/a.test.ts was not found\n")["failures"] == []


HOSTILE = {
    "vitest": ("FAIL a.test.ts > x", " ", "y"), "vitest brackets": ("FAIL a.test.ts > x", " [ a", "y"),
    "vitest rounds": ("FAIL a.test.ts > x", " (a", "y"), "vitest numbers": ("FAIL a.test.ts > x", " 1ms", "y"),
    "tests": ("Tests:", " ", "y"), "place": ("not ok 1 - a\n at", " ", "y"), "osc": ("", "\x1b]", "y"),
    "pytest": ("FAILED ", "a.py::b", " x"), "secret": ("FAILED a.py::b - token", " ", "y"),
    "jwt": ("FAILED a.py::b - ", "-eyJaaaaaaaaaaaa", " y"), "node": ("not ok 1 - ", " # SKI", "y"),
    "panic": ("thread 'a' panicked at '", "', '", "y"), "digits": ("Tests: a", "1", "y"),
    "end": ("== ", "1 a, ", "y"), "error": ("not ok 1 - a\n", "a.Erro", "y"), "blank": ("", " ", "y"),
}  # fmt: skip


@pytest.mark.parametrize("name", HOSTILE)
def test_reading_a_hostile_log_takes_time_that_grows_with_its_length(name: str) -> None:
    start, part, end = HOSTILE[name]

    def seconds(size: int) -> float:
        data = (start + part * (size // len(part)) + end).encode()
        best = 9.0
        for _ in range(3):
            began = time.process_time()
            logs.extract(data)
            best = min(best, time.process_time() - began)
        return best

    # Eight times the length takes 64 times as long when the time grows with the square.
    small, large = seconds(20_000), seconds(160_000)
    assert large < max(0.05, 24 * small), (small, large)
