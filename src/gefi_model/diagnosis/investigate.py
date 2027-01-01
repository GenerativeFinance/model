"""Rank explanations of a failing test, then try to refute them one at a time.

A cause is confirmed when all of this was seen: the unchanged failing commit fails, the good commit passes, the failing
commit with only that change reverted passes, and the last two runs repeat. Everything else stays a hypothesis.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from gefi_model.adapters.repo.git import Git, GitError
from gefi_model.adapters.repo.query import REPOSITORY, Index
from gefi_model.contracts import FailureReason, Integration
from gefi_model.diagnosis.contracts import Hypothesis, Investigation, ReplayRecord, Symptom, Tested
from gefi_model.diagnosis.lessons import Hint, hints
from gefi_model.diagnosis.plan import CutoffError, check_cutoff
from gefi_model.diagnosis.replay import Replayer, Seen
from gefi_model.diagnosis.suspects import MANIFESTS, Arm, Candidate, rank
from gefi_model.ports import KnowledgeStore
from gefi_model.retrieval.untrusted import suspicion

SHOWN = 20
SINGLES = 5  # one at a time while the order is informative; after that, halving a set finds a cause sooner


class _Run:
    """Replays within one budget. `None` means the budget is used up."""

    def __init__(self, replayer: Replayer | None, budget: int) -> None:
        self.replayer, self.left = replayer, budget
        self.records: list[ReplayRecord] = []

    def __call__(self, purpose: Any, revert: Sequence[str]) -> Seen | None:
        if self.replayer is None or self.left <= 0:
            return None
        self.left -= 1
        seen = self.replayer.run(revert)
        self.records.append(
            ReplayRecord(
                purpose=purpose, reverted=len(revert), patch_digest=seen.patch_digest, outcome=seen.outcome,
                receipt_digest=seen.receipt_digest, wall_ms=seen.wall_ms,
            )
        )  # fmt: skip
        return seen


def _commits(git: Git, good: str, bad: str, paths: Sequence[str]) -> tuple[str, ...]:
    spec = [f":(top,literal){p}" for p in paths[:50]]
    return tuple(git.run("log", "-n", "5", "--format=%H", f"{good}..{bad}", "--", *spec).decode().split())


def _all(candidates: Sequence[Candidate]) -> list[str]:
    return [p for c in candidates for p in c.paths]


def _smallest(run: _Run, pool: list[Candidate]) -> list[Candidate] | None:
    """Shrink a set whose reverting makes the test pass, by dropping halves, then smaller parts (delta debugging)."""
    parts = 2
    while len(pool) > 1:
        size = max(1, len(pool) // parts)
        for at in range(0, len(pool), size):
            rest = pool[:at] + pool[at + size :]
            seen = run("combination", _all(rest)) if rest else None
            if rest and seen is None:
                return None
            if seen and seen.outcome == "passed":
                pool, parts = rest, max(2, parts - 1)
                break
        else:
            if size == 1:
                return pool
            parts = min(len(pool), parts * 2)
    return pool


def investigate(
    git: Git, good: str | None, bad: str, bad_index: Index, symptom: Symptom, *, good_index: Index | None = None,
    replayer: Replayer | None = None, knowledge: KnowledgeStore | None = None, past: Mapping[str, int] | None = None,
    confounders: Sequence[str] = (), budget: int = 12, arm: Arm = "graph_lessons",
) -> Investigation:  # fmt: skip
    """`good` is the last known good commit. `past` maps a path to earlier confirmed causes with this fingerprint."""
    doubts = list(confounders)
    run = _Run(replayer, budget)
    if symptom.message and suspicion(symptom.message):
        symptom = symptom.model_copy(update={"message": None})
        doubts.append("The failure message was withheld because it addresses an agent.")
    order: list[Candidate] = []
    results: dict[tuple[str, ...], Tested] = {}
    withheld: list[str] = []
    changed = 0

    def close(
        status: Any, code: str | None = None, message: str = "", cause: Sequence[str] | None = None
    ) -> Investigation:
        shown = order[:SHOWN]
        chosen = [c for c in order[SHOWN:] if results.get(c.paths) == "confirmed"]
        ranked = {c.paths: n for n, c in enumerate(order, 1)}
        untested = next((c for c in order if c.paths not in results and c.score > 0), None)
        mocked = replayer is not None and replayer.integration is Integration.MOCK
        mocked = mocked or (knowledge is not None and knowledge.integration is Integration.MOCK)
        return Investigation(
            repo=REPOSITORY, symptom=symptom, good_sha=good, bad_sha=bad, changed_files=changed, status=status,
            failure=FailureReason(code=code, message=message) if code else None,
            cause=tuple(sorted(cause)) if cause else None,
            hypotheses=tuple(
                Hypothesis(
                    rank=ranked[c.paths], paths=c.paths, symbols=tuple(s[:500] for s in c.symbols[:64]), kind=c.kind,
                    score=c.score, supports=tuple(dict.fromkeys(c.supports))[:16],
                    against=tuple(dict.fromkeys(c.against))[:16], lessons=tuple(c.lessons[:16]),
                    commits=_commits(git, str(good), bad, c.paths), result=results.get(c.paths, "untested"),
                )
                for c in [*shown, *chosen]
            ),
            omitted_hypotheses=max(0, len(order) - SHOWN - len(chosen)), confounders=tuple(dict.fromkeys(doubts)),
            replays=tuple(run.records), next_replay=untested.paths if untested and status == "hypotheses" else None,
            withheld_lessons=tuple(withheld[:32]), integration=Integration.MOCK if mocked else Integration.INTEGRATED,
        )  # fmt: skip

    if bad_index.commit != bad or bad_index.repo.casefold() != REPOSITORY.casefold():
        return close("abstained", "index_of_another_commit", "The index is not of the failing repository and commit.")
    try:
        check_cutoff(git, symptom.seen_at, [bad, *([good] if good else [])])
    except CutoffError as error:
        return close("abstained", error.code, "A commit is younger than the failure, so it cannot be part of it.")
    except GitError:
        pass  # a commit that is not here is reported below
    if good is None:
        return close("abstained", "base_unavailable", "No commit is known to have passed this check.")
    try:
        git.commit(good)
        if good_index is not None and (good_index.commit, good_index.repo.casefold()) != (
            good,
            bad_index.repo.casefold(),
        ):
            return close("abstained", "index_of_another_commit", "The comparison index is not of the last good commit.")
        ancestor = git.is_ancestor(good, bad)
        changes = git.changes(good, bad)
        git.blobs(b for _, b, _ in changes.values() if b)
    except GitError:
        good_text = f"The good commit {good} is not complete in the local clone."
        good = None
        return close("abstained", "base_unavailable", good_text)
    if not ancestor:
        doubts.append("The good commit is not an ancestor of the failing one, so the range mixes two histories.")
    changed = len(changes)
    if not changes:
        return close("abstained", "nothing_changed", "Both commits have the same files, so no change can explain it.")
    if any(MANIFESTS.search(p) for p in changes):
        doubts.append("Dependencies changed. A replay in an image with fixed versions cannot see that.")
    if any(p.startswith(".github/") for p in changes):
        doubts.append("The workflow changed. A replay of one test cannot see that.")

    def ranked(found: Sequence[Hint]) -> list[Candidate]:
        return rank(arm, git, str(good), bad, good_index, bad_index, symptom, found, past)

    query = " ".join(filter(None, (symptom.test_id, symptom.message)))
    useful, withheld = hints(knowledge, query, symptom.seen_at) if arm == "graph_lessons" else ([], [])
    order = ranked(useful)

    first = run("control_failing", ())
    if first is None:
        return close("hypotheses")
    if first.outcome == "passed":
        return close("abstained", "not_reproduced", "The failing commit passes on replay. Suspect the environment.")
    if first.outcome == "unavailable":
        doubts.append(f"The control run was not possible: {first.note or 'no reason given'}.")
        return close("hypotheses")
    everything = _all(order)
    second = run("control_good", everything)
    if second is not None and second.outcome != "passed" and symptom.test_path in changes:
        # The test may be new. Judge it as it is now against the rest of the good commit.
        second = run("control_good", [p for p in everything if p != symptom.test_path])
    if second is None:
        return close("hypotheses")
    if second.outcome != "passed":
        why = f"The test does not pass on the good commit either ({second.outcome})."
        return close("abstained", "good_commit_does_not_pass", why)

    winner: list[Candidate] | None = None
    reserve = 2  # for the two repeats
    for candidate in order[:SINGLES]:
        if run.left <= reserve or candidate.score <= 0:
            break
        seen = run("counterfactual", candidate.paths)
        if seen is None:
            break
        if seen.outcome == "passed":
            winner = [candidate]
            break
        results[candidate.paths] = "refuted" if seen.outcome == "failed" else "inconclusive"
    if winner is None and len(order) > 1:
        # No single change is enough. Look for a set: first among the likely ones, then among all.
        run.left -= reserve
        likely = [c for c in order if c.score > 0]
        together = run("combination", _all(likely)) if 1 < len(likely) < len(order) else None
        winner = _smallest(run, likely if together and together.outcome == "passed" else list(order))
        run.left += reserve
        if winner is not None and len(winner) == len(order):
            winner = None
    if winner is None:
        return close("hypotheses")
    paths = _all(winner)
    again, holds = run("repeat_failing", ()), run("repeat_counterfactual", paths)
    if again is None or holds is None:
        return close("hypotheses")
    if again.outcome != "failed" or holds.outcome != "passed":
        results.clear()
        return close(
            "abstained", "nondeterministic", "The same bytes gave different results, so no replay is evidence."
        )
    # A lesson that was revoked while this ran must not show in the result.
    if any(c.lessons for c in order):
        fresh, withheld = hints(knowledge, query, symptom.seen_at)
        gone = sorted({h.lesson for h in useful} - {h.lesson for h in fresh})
        if gone:
            withheld += [f"{name}: withdrawn_during_the_investigation" for name in gone]
            order = ranked([h for h in useful if h.lesson not in gone])
    for candidate in winner:
        results[candidate.paths] = "confirmed"
    return close("confirmed", cause=paths)
