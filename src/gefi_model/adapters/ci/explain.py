"""Classify one recorded run attempt, name the first supported failure and propose one command (#15).

The rules keep apart what the evidence says from what it cannot say. A conclusion without verified evidence is never a
pass. A test that failed once is `likely` a code failure, not certainly one. `flaky` needs a pass and a failure of the
same check on the same bytes. When job and report disagree, both statements stay and the outcome is `unsupported`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from gefi_model.adapters.ci.contracts import (
    AffectedPath,
    AssertionSummary,
    CiExplanation,
    Confidence,
    Diagnosis,
    FailureSite,
    Outcome,
    RunBinding,
)
from gefi_model.adapters.ci.evidence import comparable
from gefi_model.adapters.ci.replay import DOTTED, command, exists, python_file
from gefi_model.adapters.repo.extract import workflow_jobs
from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.adapters.repo.query import Index, Span
from gefi_model.contracts import Integration
from gefi_model.retrieval.untrusted import suspicion

CODE_KINDS = ("test_failed", "compile_error", "command_failed")
WAITED = ("preflight_failed", "not_run_after")
ENVIRONMENT = re.compile(
    r"ENOSPC|No space left on device|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|Could not resolve host|"
    r"Temporary failure in name resolution|received a shutdown signal|lost communication with the server|"
    r"429 Too Many Requests|rate limit exceeded|out of memory|Cannot allocate memory",
    re.IGNORECASE,
)


def _check(check: dict[str, Any], others: Sequence[dict[str, Any]]) -> Diagnosis:
    """One check that did not pass, judged with the same check in other attempts on the same source bytes."""
    name, status, kind = check["name"], check["status"], check["kind"] or "unexplained"
    counts = check["counts"] or {}

    def say(outcome: Outcome, confidence: Confidence, reason: str, basis: str) -> Diagnosis:
        return Diagnosis(outcome=outcome, confidence=confidence, check=name, reason=reason, basis=basis[:500])

    if status in ("skipped", "not_run"):
        return say("skipped", "supported", "check_not_run", "The lane report says this check did not run.")
    if status == "cancelled":
        return say("cancelled", "supported", "check_cancelled", "The lane report says this check was cancelled.")
    if kind in WAITED:
        return say("skipped", "supported", "waited_for_another_check", "It was blocked by an earlier check.")
    if status == "blocked":
        reason = "tool_missing" if kind == "tool_missing" else "check_blocked"
        return say("infrastructure_failure", "likely", reason, "The runner could not start this check.")
    if status == "failed" and any(o["name"] == name and o["status"] == "passed" for o in others):
        return say("flaky", "likely", "passed_and_failed_on_same_source", "Another attempt passed on the same bytes.")
    if check["exit_code"] == 124:
        return say("unsupported", "possible", "command_timed_out", "A slow runner and a hanging test look the same.")
    if ENVIRONMENT.search(check["message"] or ""):
        return say(
            "infrastructure_failure", "possible", "environment_message",
            "The message names a network, disk, memory or runner problem. A code fault can print the same words.",
        )  # fmt: skip
    if kind in CODE_KINDS:
        again = bool(check["fingerprint"]) and any(
            o["name"] == name and o["status"] == "failed" and o["fingerprint"] == check["fingerprint"] for o in others
        )
        if again:
            return say("code_failure", "supported", kind, "The same failure happened in another attempt.")
        return say("code_failure", "likely", kind, "The tool reported a failure. It was seen in one attempt only.")
    if kind == "counts_invalid" and counts.get("skipped") and not counts.get("failed"):
        return say(
            "skipped", "supported", "tests_skipped", f"{counts['skipped']} tests were skipped, which CI refuses."
        )
    return say("unsupported", "possible", "no_named_failure", "The report gives no test, file or tool error.")


def _job(receipt: dict[str, Any], state: str) -> Diagnosis | None:
    """What GitHub's own conclusion supports without any artifact."""
    conclusion, phase = receipt["conclusion"], receipt["failed_phase"]

    def say(outcome: Outcome, confidence: Confidence, reason: str, basis: str) -> Diagnosis:
        return Diagnosis(outcome=outcome, confidence=confidence, reason=reason, basis=basis)

    if conclusion == "cancelled":
        return say("cancelled", "supported", "job_cancelled", "GitHub reports the job as cancelled.")
    if conclusion == "skipped":
        return say("skipped", "supported", "job_skipped", "GitHub reports the job as skipped.")
    if conclusion == "startup_failure":
        return say("infrastructure_failure", "supported", "job_never_started", "GitHub could not start the job.")
    if phase == "setup" and state != "verified":
        return say(
            "infrastructure_failure", "possible", "failed_before_the_lane",
            "A setup step failed before any test. A broken lockfile in the change would look the same.",
        )  # fmt: skip
    if conclusion == "timed_out" and state != "verified":
        return say("infrastructure_failure", "possible", "job_timed_out", "A hanging test would look the same.")
    return None


def _without_evidence(state: str, findings: list[dict[str, Any]]) -> Diagnosis:
    table: dict[str, tuple[Outcome, str, str]] = {
        "expired": ("expired_evidence", "artifact_expired", "The artifact expired before it was collected."),
        "rejected": (
            "rejected_evidence", "attribution_blocked",
            "The artifact contradicts the receipt or itself, so nothing in it is attributed to this run.",
        ),
        "evidence_missing": ("missing_evidence", "evidence_incomplete", "The upload is partial."),
    }  # fmt: skip
    outcome, reason, basis = table.get(
        state, ("missing_evidence", "no_artifact", "No artifact is available for this attempt.")
    )
    return Diagnosis(outcome=outcome, confidence="supported", reason=reason, basis=basis)


def _span(index: Index, site: dict[str, Any], lane: str) -> tuple[str, Span | None] | None:
    """The failing file in the index and the symbol that holds the failure."""
    file, line, test_id = site["file"], site["line"], site["test_id"]
    if site["kind"] == "test_failed" and test_id and lane == "python":
        path = python_file(index, test_id, file)
        if path is not None:
            return path, index.test_symbol(path, test_id)
        if DOTTED.fullmatch(test_id) or "::" in test_id:
            return None  # A stack frame cannot disambiguate a test identity.
    if file is None or not exists(index, file) or str(index.file(file)[3]).startswith("withheld:"):
        return None
    if site["kind"] == "test_failed" and test_id and (span := index.test_symbol(file, test_id)):
        return file, span
    return file, index.enclosing(file, line) if line and line <= (index.file(file)[4] or 0) else None


def affected(index: Index, path: str, span: Span | None) -> list[AffectedPath]:
    """What the failing place calls and imports. These are places to read, not suspects."""
    out = [AffectedPath(path=path, symbol=span.name if span else None, relation="failing_file")]
    seen = {(path, None)}
    seen_files = {path}
    rows = index.db.execute(
        "SELECT kind,line,dst,symbol,caller FROM edges WHERE src=? AND status='resolved' AND dst IS NOT NULL AND "
        "kind IN ('call','import','require','use','mod') ORDER BY kind, id", (path,)
    )  # fmt: skip
    for kind, line, dst, uid, caller in rows:
        if dst == path or (kind == "call" and span and (
            not span.start <= line <= span.end or (caller and caller.partition("#")[2].rsplit("@", 1)[0] != span.name)
        )):  # fmt: skip
            continue
        name = uid.split("#", 1)[-1].rsplit("@", 1)[0] if kind == "call" and uid else None
        if (dst, name) in seen or (name is None and dst in seen_files):
            continue
        seen.add((dst, name))
        seen_files.add(dst)
        out.append(
            AffectedPath(
                path=dst, symbol=name,
                relation="called_by_failing_test" if kind == "call" else "imported_by_failing_test",
            )
        )  # fmt: skip
        if len(out) == 32:
            break
    return out


def _site(check: dict[str, Any]) -> dict[str, Any]:
    message = check["message"]
    warning = suspicion(message) if message else None
    return {
        "check": check["name"], "kind": check["kind"], "fingerprint": check["fingerprint"], "file": check["file"],
        "test_id": check["test_id"], "line": check["line"], "message": None if warning else (message or None),
        "message_warning": warning,
    }  # fmt: skip


def _workflow(git: Git | None, receipt: dict[str, Any]) -> str | None:
    """None when the workflow at that revision has the job; otherwise the reason it is not known."""
    if git is None:
        return "workflow_not_checked: no product clone was given"
    try:
        text = git.show(receipt["workflow_sha"], receipt["workflow_path"]).decode()
    except (GitError, UnicodeDecodeError):
        return "workflow_not_checked: the workflow revision is not in the local clone"
    if not any(j["job"] == receipt["lane"] for j in workflow_jobs(text)):
        return "workflow_job_unknown: the workflow has no such job at this revision"
    return None


def _gap(evidence: dict[str, Any], missing: int, conclusion: str) -> tuple[str, str] | None:
    """What keeps a lane without a failure from being a pass. Only the absence of every gap makes one."""
    if not evidence.get("checks"):
        return "no_check_recorded", "The evidence is intact and holds no check, so nothing was shown to pass."
    if evidence["uncovered"] or missing:
        return "expected_results_missing", "Nothing failed, but expected results are absent."
    if any(a["binding"] != "bound" for a in evidence["assertions"]):
        return (
            "results_not_bound",
            "Nothing failed, but the results of single tests are not of this attempt.",
        )
    if conclusion != "success":
        return "job_not_successful", "Nothing failed, but GitHub does not report the job as successful."
    return None


def explain(
    record: dict[str, Any], others: Sequence[dict[str, Any]] = (), index: Index | None = None, git: Git | None = None
) -> CiExplanation:
    """`others` are verified records of the same lane and commit; `index` must be of the tested commit to be used."""
    receipt, evidence = record["receipt"], record["evidence"]
    state = evidence["state"]
    checks = evidence.get("checks", []) if state == "verified" else []
    assertions = evidence.get("assertions", []) if state == "verified" else []
    unknowns: list[str] = []
    conflicts: list[str] = []
    if note := _workflow(git or (index.git if index else None), receipt):
        unknowns.append(note)
    elsewhere = [c for o in others if comparable(record, o) for c in o["evidence"]["checks"]]
    bad = [c for c in checks if c["status"] != "passed"]
    found = [_check(c, elsewhere) for c in bad]
    job = _job(receipt, state)
    if state != "verified":
        found = [d for d in (job, _without_evidence(state, evidence["findings"])) if d is not None]
        unknowns.append("Every test result of this attempt is unknown.")
    else:
        if job is not None:
            found.insert(0, job)
        passed = {c["name"] for c in checks if c["status"] == "passed"}
        for name in sorted({c["name"] for c in elsewhere if c["status"] == "failed"} & passed):
            found.append(
                Diagnosis(
                    outcome="flaky", confidence="likely", check=name, reason="passed_and_failed_on_same_source",
                    basis="Another attempt failed on the same bytes.",
                )
            )  # fmt: skip
        if receipt["conclusion"] == "success" and bad:
            conflicts.append("GitHub reports success, but the lane report has checks that did not pass.")
        if receipt["conclusion"] == "failure" and not bad:
            where = {"setup": " A setup step failed.", "after": " A step after the lane failed."}
            conflicts.append(
                "GitHub reports failure, but every check in the lane report passed."
                + where.get(receipt["failed_phase"] or "", "")
            )
        unknowns += [f"{u['check']}: {u['state']}, so not known to have passed" for u in evidence["uncovered"]][:32]
        if not assertions:
            unknowns.append("Per-test outcomes are unknown: the artifact has no bound assertion document.")
        if any(a["binding"] != "bound" for a in assertions):
            unknowns.append("An assertion document is not bound to this artifact and was ignored.")
    missing = sum((a.get("counts") or {}).get("missing", 0) for a in assertions)
    if missing:
        unknowns.append(f"{missing} expected assertions have no outcome. They are unknown, not passed.")

    waits = [d for d in found if d.reason != "waited_for_another_check"]
    lead = waits[0] if waits else found[0] if found else None
    if lead is not None and lead.outcome == "flaky" and not bad:
        lead = None
    if conflicts:
        lead = Diagnosis(outcome="unsupported", confidence="possible", reason="conflicting_sources", basis=conflicts[0])
        found.append(lead)
    elif lead is None and (gap := _gap(evidence, missing, receipt["conclusion"])):
        lead = Diagnosis(outcome="missing_evidence", confidence="supported", reason=gap[0], basis=gap[1])
        found.append(lead)
    elif lead is None:
        lead = Diagnosis(
            outcome="passed", confidence="supported", reason="all_expected_checks_passed",
            basis="Every expected check of the lane passed in verified evidence.",
        )  # fmt: skip
        found.append(lead)

    failing = next((c for c in bad if c["name"] == lead.check), bad[0] if bad else None)
    site, places, action = None, [], None
    if failing is not None:
        facts = _site(failing)
        source = None
        usable = index if index is not None and (index.commit, index.repo.casefold()) == (
            receipt["tested_sha"], receipt["repo"].casefold(),
        ) else None  # fmt: skip
        if usable is None:
            unknowns.append("No index of the tested commit, so the failure is not traced to a symbol.")
        elif at := _span(usable, facts, receipt["lane"]):
            path, span = at
            if span is None and receipt["lane"] == "python" and facts["kind"] == "test_failed" and facts["test_id"]:
                places = [AffectedPath(path=path, symbol=None, relation="failing_file")]
                unknowns.append("The named test has no unique indexed definition in the matched file.")
            else:
                places = affected(usable, path, span)
            if facts["file"] is not None and facts["file"] != path:
                unknowns.append("The reported frame and the indexed test are in different files.")
                facts["line"] = None
            elif span and facts["line"] is not None and not span.start <= facts["line"] <= span.end:
                facts["line"] = None
            facts["file"] = path
            facts["symbol"] = span.name if span else None
            if span:
                source = usable.cite(path, span.start, span.end).reference
        else:
            unknowns.append("The failure names no file or test that exists at the tested commit.")
        site = FailureSite(**facts, source=source)
        action = command(usable, receipt["lane"], failing["name"], failing["test_id"], failing["file"])
    summaries = []
    for a in assertions:
        n = a.get("counts") or {}
        summaries.append(
            AssertionSummary(
                group=a["group"] or a["path"], binding=a["binding"], passed=n.get("passed", 0),
                failed=n.get("failed", 0), skipped=n.get("skipped", 0) + n.get("todo", 0), unknown=n.get("missing", 0),
            )
        )  # fmt: skip
    artifact = receipt["artifact"] or {}
    names = [":".join(str(f[k]) for k in ("code", "field", "path") if f.get(k)) for f in evidence["findings"]]
    return CiExplanation(
        run=RunBinding(
            **{k: receipt[k] for k in (
                "repo", "workflow_path", "workflow_sha", "event", "head_sha", "tested_sha", "run_id", "run_attempt",
                "lane", "job_id", "conclusion",
            )},
            artifact_id=artifact.get("id"), artifact_sha256=artifact.get("sha256"),
            manifest_sha256=evidence.get("manifest_sha256"), receipt_digest=record["receipt_digest"],
        ),
        integration=Integration(receipt["integration"]), evidence=state,
        evidence_findings=tuple(n[:500] for n in names[:64]), outcome=lead.outcome, confidence=lead.confidence,
        diagnoses=tuple(found[:256]), conflicts=tuple(conflicts), first_failure=site, affected=tuple(places),
        next_command=action, assertions=tuple(summaries), unknowns=tuple(u[:500] for u in unknowns[:64]),
        fingerprint_policy=(evidence.get("policies") or {}).get("normalization"),
    )  # fmt: skip
