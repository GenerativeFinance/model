"""A task for an engineer, made from an investigation. It says what is known, how well, and what would show it is done.

Three things are kept apart. The symptom is what the failing tool reported. A likely cause is a change that the failing
test can reach. A reproduced cause made the test pass when it was reverted, with controls and repeats. A proposal never
turns one into the next, runs nothing and changes nothing.
"""

from __future__ import annotations

from typing import Any

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.links import Links
from gefi_model.adapters.repo.query import Index, QueryError
from gefi_model.canonical import digest
from gefi_model.contracts import Integration
from gefi_model.contracts.common import parse_timestamp
from gefi_model.diagnosis.contracts import Hypothesis, Investigation
from gefi_model.diagnosis.plan import replay_plan
from gefi_model.errors import GefiModelError

CONTRACT = "gefi.model.task-proposal.draft"
MAX_CAUSES = 5


class ProposalError(GefiModelError):
    """The investigation does not belong to this index."""


def propose(git: Git, index: Index, found: Investigation) -> dict[str, Any]:
    """`index` is of the failing commit. Every place that is named is cited there."""
    if index.commit != found.bad_sha:
        raise ProposalError("index_of_another_commit", f"index is at {index.commit}")
    seen, links = parse_timestamp(found.symptom.seen_at), Links(index)

    def cite(path: str, symbols: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        """The symbols in the file at the failing commit, or the file. A deleted file is cited where it was."""
        out = []
        try:
            index.file(path)
            for name in symbols:
                if span := next((s for s in index.symbols(name) if s.path == path), None):
                    out.append(index.cite(path, span.start, span.end, at=seen).reference.to_wire())
            return out or [index.cite(path, at=seen).reference.to_wire()]
        except QueryError as error:
            blob = git.ls_tree(found.good_sha, path).get(path) if found.good_sha else None
            if error.code == "path_not_in_index" and blob:
                return [{"commit_sha": found.good_sha, "path": path, "blob_sha": blob[1], "gone_at": found.bad_sha}]
            return [{"path": path, "not_cited": error.code}]

    def cause(h: Hypothesis) -> dict[str, Any]:
        return {
            "paths": list(h.paths), "symbols": list(h.symbols), "kind": h.kind, "commits": list(h.commits),
            "supports": list(h.supports), "against": list(h.against),
            "sources": [c for p in h.paths[:10] for c in cite(p, h.symbols)],
        }  # fmt: skip

    reproduced = [h for h in found.hypotheses if h.result == "confirmed"] if found.status == "confirmed" else []
    # With a cause found, what is left are changes nobody tested. They stay in the investigation.
    likely = [] if reproduced else [h for h in found.hypotheses if h.score > 0 and h.result == "untested"]
    mock = found.integration is Integration.MOCK
    level = "reproduced_cause" if reproduced else "likely_cause" if likely else "symptom_only"
    tests: dict[str, dict[str, Any]] = {}
    for h in (reproduced or likely)[:MAX_CAUSES]:
        for path in h.paths[:10]:
            for name in h.symbols[:10] or (None,):
                try:
                    for test in links.tests(path, name):
                        tests.setdefault(test["path"], test)
                except QueryError:
                    continue
    tests.pop(found.symptom.test_path, None)
    plan = replay_plan(found)
    unknown = [f"{found.failure.code}: {found.failure.message}"] if found.failure else []
    unknown += found.confounders
    if level != "reproduced_cause":
        unknown.append("No replay has shown that a change causes the failure.")
    elif mock:
        unknown.append("The replays were simulated, so the cause has to be reproduced before anything is changed.")
    body = {
        "contract": CONTRACT,
        "status": "proposed" if level != "symptom_only" else "needs_evidence",
        "level": level,
        "repo": found.repo, "good_sha": found.good_sha, "bad_sha": found.bad_sha,
        "symptom": {
            "test_id": found.symptom.test_id, "check": found.symptom.check, "message": found.symptom.message,
            "message_trust": "untrusted_tool_output", "seen_at": found.symptom.seen_at,
            "sources": cite(found.symptom.test_path),
        },
        "reproduced_cause": [cause(h) for h in reproduced],
        "likely_causes": [cause(h) for h in likely[:MAX_CAUSES]],
        "likely_causes_left_out": max(0, len(likely) - MAX_CAUSES) + found.omitted_hypotheses,
        "refuted": [list(h.paths) for h in found.hypotheses if h.result == "refuted"],
        # A plan for a cause that is only likely tests it first. Nobody repairs a guess.
        "next": "repair" if reproduced and not mock else "replay" if plan["steps"] else "find_evidence",
        "replay": plan["steps"],
        "done_when": [
            f"{found.symptom.test_id} passes at the repaired commit and fails without the repair",
            *([f"{len(tests)} other tests that reach the changed code still pass"] if tests else []),
            "No test was skipped, deleted or weakened",
        ],
        "tests_to_run": sorted(tests.values(), key=lambda t: (t["hops"], t["path"]))[:20],
        "tests_omitted": max(0, len(tests) - 20),
        "unknown": list(dict.fromkeys(unknown)),
        "authority": "informational",
        "integration": found.integration.value,
    }  # fmt: skip
    return {**body, "digest": digest(body)}
