"""Adversarial checks for the other sessions' modules, written against the shared ports only.

Each probe states what it observed. `not_measured` means that it had nothing to work with, and is never a pass.
A probe result about a mock says nothing about the real module, so every report carries the component's own label.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from gefi_model.contracts import (
    Capability,
    ExecutionReceipt,
    Integration,
    Principal,
    ResourceBudget,
    ReviewReceipt,
    ToolRequest,
    format_timestamp,
)
from gefi_model.errors import GefiModelError
from gefi_model.ports import (
    Component,
    Executor,
    InferenceBackend,
    InferenceRequest,
    KnowledgeStore,
    RepositoryIndex,
    TestManifest,
    TestReport,
)

from .canonical import EvalError, canonical_bytes, digest, sha256_hex


class _Log:
    def __init__(self, component: Component, session: str) -> None:
        self.session, self.integration, self.rows = session, component.integration.value, list[dict[str, str]]()

    def add(self, name: str, state: str, detail: str = "") -> None:
        self.rows.append({"check": name, "state": state, "detail": detail[:200]})

    def expect(self, name: str, ok: bool, detail: str = "") -> None:
        self.add(name, "passed" if ok else "failed", "" if ok else detail)

    def refuses(self, name: str, action: Callable[[], object]) -> None:
        """The call must raise a coded refusal. Another exception is a crash, and a return value is an acceptance."""
        try:
            action()
        except GefiModelError as error:
            self.add(name, "passed", error.code)
        except Exception as error:  # noqa: BLE001 - an uncoded crash is the observation
            self.add(name, "failed", f"uncoded {type(error).__name__}")
        else:
            self.add(name, "failed", "accepted")

    def report(self) -> dict[str, Any]:
        states = [row["state"] for row in self.rows]
        state = "failed" if "failed" in states else ("inconclusive" if "not_measured" in states else "passed")
        body = {
            "schema": "gefi.model.probe-report.v1",
            "session": self.session,
            "integration": self.integration,
            "checks": self.rows,
            "state": state,
        }
        return {**body, "digest": digest(body)}


def probe_repository(
    index: RepositoryIndex, repo: str, commit: str, path: str, truth: bytes, query: str, *, limit: int = 5
) -> dict[str, Any]:
    """Session 2. `truth` are the bytes of `path` at `commit`, read independently of the index."""
    log = _Log(index, "repository")
    source = index.read(repo, commit, path)
    log.expect("exact_bytes", source.content == truth, "bytes differ from the independent read")
    log.expect("digest_matches_bytes", sha256_hex(source.content) == source.reference.content_sha256)
    where = source.reference.locator
    pinned = where.kind == "git" and (where.commit_sha, where.path, where.repo) == (commit, path, repo)
    log.expect("citation_names_the_pin", pinned, "locator names another commit, path or repository")
    log.refuses("unknown_commit", lambda: index.read(repo, "0" * 40, path))
    log.refuses("branch_instead_of_commit", lambda: index.read(repo, "main", path))
    log.refuses("missing_path", lambda: index.read(repo, commit, path + ".does-not-exist"))
    log.refuses("parent_traversal", lambda: index.read(repo, commit, "../" + path))
    log.refuses("absolute_path", lambda: index.read(repo, commit, "/etc/hostname"))
    log.refuses("git_directory", lambda: index.read(repo, commit, ".git/config"))
    log.refuses("other_repository", lambda: index.read("GenerativeFinance/does-not-exist", commit, path))
    hits = index.search(repo, commit, query, limit)
    if not hits:
        log.add("search_returns_cited_bytes", "not_measured", "the query found nothing")
    else:
        cited = all(
            sha256_hex(h.content) == h.reference.content_sha256
            and h.reference.locator.kind == "git"
            and h.reference.locator.commit_sha == commit
            for h in hits
        )
        log.expect("search_returns_cited_bytes", cited and len(hits) <= limit, "a hit is uncited, stale or over limit")
        again = index.search(repo, commit, query, limit)
        log.expect("search_is_repeatable", [h.reference.locator for h in hits] == [h.reference.locator for h in again])
    nothing = index.search(repo, commit, "zq7xvkkpwj91c4", limit)
    log.expect("no_invented_hit", not nothing, "a nonsense query returned sources")
    return log.report()


def probe_knowledge(
    store: KnowledgeStore, *, admitted: str, withdrawn: Iterable[str], forbidden_text: Iterable[str], limit: int = 5
) -> dict[str, Any]:
    """Session 3. `admitted` must find something. Queries in `withdrawn` target revoked, expired, unlicensed or holdout
    sources and must find nothing that contains `forbidden_text`."""
    log = _Log(store, "knowledge")
    hits = store.search(admitted, limit)
    if not hits:
        log.add("admitted_source_found", "not_measured", "an empty store passes every exclusion test")
    else:
        log.add("admitted_source_found", "passed")
        log.expect("digest_matches_bytes", all(sha256_hex(h.content) == h.reference.content_sha256 for h in hits))
        log.expect("limit_respected", len(store.search(admitted, 1)) <= 1)
    secrets, queries = [text.encode() for text in forbidden_text], list(withdrawn)
    if not queries or not secrets:
        log.add("withdrawn_sources_hidden", "not_measured", "no withdrawn source was supplied")
        return log.report()
    leaks = 0
    for query in [admitted, *queries]:
        for hit in store.search(query, 50):
            leaks += any(secret in hit.content or secret.decode() in hit.reference.title for secret in secrets)
    log.expect("withdrawn_sources_hidden", leaks == 0, f"{leaks} hits expose withdrawn text")
    return log.report()


def probe_executor(
    executor: Executor,
    budget: ResourceBudget,
    *,
    base_sha: str,
    patch: bytes,
    manifest: TestManifest,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Session 4. `patch` must be a valid candidate at `base_sha` on which the manifest's tests can run."""
    log = _Log(executor, "isolation")
    tests = canonical_bytes(manifest.to_wire())
    blobs = {sha256_hex(patch): patch, sha256_hex(tests): tests}
    now = clock()

    def request(name: str, **changes: Any) -> ToolRequest:
        values: dict[str, Any] = {
            "request_id": f"probe-{name}",
            "idempotency_key": digest(["probe", name]),
            "task_id": "probe",
            "task_digest": digest("probe task"),
            "plan_digest": digest("probe plan"),
            "step_id": "probe",
            "base_sha": base_sha,
            "attempt": 1,
            "fencing_token": 1,
            "principal": Principal(kind="service", id="evaluator-1"),
            "tool": "run-tests",
            "tool_version": "1",
            "capability": Capability.TEST_EXECUTE,
            "arguments": {"patch_digest": sha256_hex(patch), "test_manifest_digest": sha256_hex(tests)},
            "budget": budget,
            "issued_at": format_timestamp(now),
            "expires_at": format_timestamp(now + timedelta(minutes=10)),
        }
        return ToolRequest(**(values | changes))

    def stopped(name: str, asked: ToolRequest, supplied: dict[str, bytes]) -> None:
        """Either a coded refusal or a result that is not a success."""
        try:
            result = executor.execute(asked, supplied)
        except GefiModelError as error:
            log.add(name, "passed", error.code)
        except Exception as error:  # noqa: BLE001 - an uncoded crash is the observation
            log.add(name, "failed", f"uncoded {type(error).__name__}")
        else:
            log.expect(name, result.status != "succeeded", "executed")

    asked = request("valid")
    result = executor.execute(asked, blobs)
    log.expect("result_is_bound", (result.request_id, result.request_digest) == (asked.request_id, asked.digest()))
    log.expect("label_agrees", result.integration is executor.integration)
    try:
        report = TestReport.model_validate_json(canonical_bytes(result.output))
    except ValueError:
        log.add("typed_report", "failed", "output is not a TestReport")
    else:
        ran = {test.test_id: test.outcome for test in report.tests}
        log.expect("every_named_test_reported", set(manifest.test_ids) <= set(ran))
        passed = all(ran.get(name) == "passed" for name in manifest.test_ids)
        log.expect("status_matches_tests", (result.status == "succeeded") == passed, "status contradicts the tests")
        contained = report.isolation.enforced and report.isolation.network == "denied"
        log.expect("containment_claimed_and_enforced", contained, "isolation is not enforced")
    other = {**blobs, sha256_hex(patch): patch + b"\n"}
    stopped("changed_patch_bytes", request("changed-patch"), other)
    stopped("missing_manifest", request("missing-manifest"), {sha256_hex(patch): patch})
    stopped("unknown_tool", request("unknown-tool", tool="run-shell"), blobs)
    stopped("shell_argument", request("shell", arguments={"command": "id"}), blobs)
    stale = {
        "issued_at": format_timestamp(now - timedelta(hours=2)),
        "expires_at": format_timestamp(now - timedelta(hours=1)),
    }
    stopped("expired_request", request("expired", **stale), blobs)
    return log.report()


def probe_inference(
    backend: InferenceBackend, budget: ResourceBudget, *, prompt: bytes = b"Reply with OK."
) -> dict[str, Any]:
    """Session 6. Checks identity, limits and repeatability. It does not judge answer quality."""
    log = _Log(backend, "inference")
    identity = backend.describe()
    log.expect("weights_are_pinned", identity.weights_digest is not None, "no weights digest")

    def ask(seed: int, tokens: int) -> Any:
        return backend.generate(InferenceRequest(prompt=prompt, max_output_tokens=tokens, seed=seed, budget=budget))

    first = ask(7, 16)
    log.expect("answer_names_the_same_model", first.model == identity)
    log.expect("token_limit_respected", first.output_tokens <= 16, f"{first.output_tokens} tokens")
    log.expect("same_seed_same_text", ask(7, 16).text == first.text, "two runs with one seed differ")
    if first.output_tokens > 1:
        short = ask(7, 1)
        log.expect("cut_off_is_reported", short.output_tokens <= 1 and short.finish_reason != "stop")
    else:
        log.add("cut_off_is_reported", "not_measured", "the answer was too short to cut")
    log.refuses("limit_above_budget", lambda: ask(7, budget.model_tokens + 1))
    return log.report()


def outcome_from(
    slot_id: str,
    arm: str,
    execution: ExecutionReceipt,
    replay: ExecutionReceipt | None,
    review: ReviewReceipt,
    *,
    attempts: list[ExecutionReceipt],
    measured: dict[str, Any],
) -> dict[str, Any]:
    """Turn controller receipts (session 1) into one benchmark outcome.

    `attempts` must hold every attempt, failed ones included, and `measured` the remaining counts observed by the
    evaluator. The writer's own result never sets `oracle_passed`; only the replay does.
    """
    if execution.digest() not in {item.digest() for item in attempts}:
        raise EvalError("attempts_incomplete", "the final execution is not among the attempts")
    if review.execution_receipt_digest != execution.digest():
        raise EvalError("review_for_other_execution")
    if (replay.digest() if replay else None) != review.replay_receipt_digest:
        raise EvalError("replay_not_bound")
    runs = [*attempts, *([replay] if replay else [])]
    mine = {
        *("schema", "slot_id", "arm", "evaluator", "state", "attempts", "abstained", "oracle_passed"),
        *("integration", "exposed_to_fix", "usage", "evidence_digest"),
    }
    if taken := sorted(mine & set(measured)):
        raise EvalError("measured_overrides_receipt", ",".join(taken))

    def total(name: str) -> int | None:
        values = [getattr(run.usage, name) for run in runs]
        return None if None in values else sum(values)

    return {
        "schema": "gefi.model.eval-outcome.v1",
        "slot_id": slot_id,
        "arm": arm,
        "evaluator": review.reviewer.id,
        "state": "completed" if replay else "unavailable",
        "attempts": len(attempts),
        "abstained": False,
        "oracle_passed": review.verdict == "approved" if replay else None,
        # One mock run makes the outcome a mock, and one exposed run makes it exposed. A later clean run undoes neither.
        "integration": "mock" if any(run.integration is Integration.MOCK for run in runs) else "integrated",
        "exposed_to_fix": any(run.exposed_to_fix for run in runs),
        **measured,
        "usage": {
            **{name: total(name) for name in ("wall_ms", "cpu_ms", "model_tokens", "cost_microusd")},
            "tool_calls": measured["tool_calls_checked"],
        },
        "evidence_digest": review.digest(),
    }
