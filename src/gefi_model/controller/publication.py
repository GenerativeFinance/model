"""From a reviewed packet to a draft pull request, and back from review and CI to a revision.

A person permits one exact packet. Then up to four effects happen at the forge: a branch, a commit, a draft and, for a
later packet, one notice. Each effect has a key that depends only on the task and the packet. It is recorded before it
is sent, and before it is sent again the forge is asked whether it already happened. So neither a repeated call nor a
crash at any point makes a second branch, pull request or notice.

This module cannot mark a draft ready, approve, merge, delete or rewrite anything: the forge port has no such method.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts import FailureReason, Principal, parse_timestamp
from gefi_model.controller.documents import CheckPolicy, Feedback, PublicationPermit, ReviewPacket
from gefi_model.controller.engine import MAX_APPROVAL_SECONDS, SERVICE, Controller, Lease, TaskView
from gefi_model.controller.feedback import classify, other_failures, verdicts
from gefi_model.controller.journal import Transaction
from gefi_model.controller.states import State
from gefi_model.errors import GefiModelError, PolicyError, ReasonCode
from gefi_model.paths import any_overlap
from gefi_model.ports import CheckRun, Forge, Pull

KIND = "publication"
EFFECT_SECONDS = 120
MAX_TRIES = 5
Analyst = Callable[[CheckRun], FailureReason]


@dataclass(frozen=True)
class Published:
    number: int
    branch: str
    head_sha: str


def branch_of(task_digest: str) -> str:
    return f"gefi/task-{task_digest[:24]}"


def marker(task_digest: str) -> str:
    return f"<!-- gefi-task:{task_digest} -->"


def plain_failure(check: CheckRun) -> FailureReason:
    """Names the check and, for a TAP log, the numbers of the failed tests. The log is untrusted and is not repeated."""
    numbers = dict.fromkeys(match.decode() for match in re.findall(rb"(?m)^not ok (\d{1,6})\b", check.log))
    where = f" in test {', '.join(list(numbers)[:20])}" if numbers else ""
    return FailureReason(code="check_failed", message=_line(f"The check {check.name} failed{where}"))


class PublicationDesk:
    """Without a `policy` nobody has said which checks count. Then none can clear a draft or ask for a revision."""

    def __init__(
        self,
        controller: Controller,
        forge: Forge,
        analyst: Analyst = plain_failure,
        policy: CheckPolicy | None = None,
    ) -> None:
        self._c, self._forge, self._analyst, self._policy = controller, forge, analyst, policy

    # A person permits --------------------------------------------------------------------------------------------

    def permit(
        self, task_id: str, operator: Principal, *, packet_digest: str, base_branch: str = "main", seconds: int = 3600
    ) -> str:
        """Record that an operator lets this exact packet become a draft. Returns the digest of the permit."""
        c = self._c
        c._require_operator(operator)
        if not 0 < seconds <= MAX_APPROVAL_SECONDS:
            raise PolicyError(ReasonCode.INVALID_FIELD, "a permit lasts at most one day")
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            packet = self._current(tx, row, packet_digest)
            c._require_independent(operator, packet.proposal.proposer)
            document = PublicationPermit(
                task_id=task_id,
                packet_digest=packet_digest,
                repo=packet.task.repo,
                base_branch=base_branch,
                permitted_by=operator,
                permitted_at=c._stamp(tx.now),
                expires_at=min(c._stamp(tx.now + seconds), packet.expires_at),
            )
            identity = tx.put(document.canonical())
            tx.sql.execute(
                "INSERT OR IGNORE INTO permits (digest, task_id, kind) VALUES (?, ?, ?)", (identity, task_id, KIND)
            )
            c._note(tx, row, "publication_permitted", operator, [identity])
            return identity

    def withdraw(self, permit_digest: str, operator: Principal) -> None:
        c = self._c
        c._require_operator(operator)
        with c._journal.transaction() as tx:
            row = tx.sql.execute(
                "SELECT task_id FROM permits WHERE digest = ? AND kind = ?", (permit_digest, KIND)
            ).fetchone()
            if row is None:
                raise PolicyError("permit_unknown", "no such permit")
            tx.sql.execute("UPDATE permits SET withdrawn = 1 WHERE digest = ?", (permit_digest,))
            c._note(tx, c._row(tx, row["task_id"]), "permit_withdrawn", operator, [permit_digest])

    # The service publishes ---------------------------------------------------------------------------------------

    def publish(self, permit_digest: str) -> Published:
        """Make the draft, or bring the existing one up to date. Safe to repeat until it returns."""
        self._c._journal.require_sound()
        with self._c._journal.transaction() as tx:
            permit, packet = self._live(tx, permit_digest)
            patch = tx.get(packet.proposal.candidate.patch_digest)
            earlier = self._done(tx, permit.task_id, "commit", besides=_key("commit", [permit.packet_digest]))
            opened = self._done(tx, permit.task_id, "pull")
        task, repo = packet.task, permit.repo
        name, base = branch_of(task.digest()), task.base_sha
        if permit.base_branch != self._forge.base_branch:
            raise PolicyError("base_denied", "this forge makes drafts for another branch")
        if self._forge.head(repo, permit.base_branch) != base:
            raise PolicyError("base_changed", "the target branch has moved since the packet was made")
        self._no_overlap(repo, name, permit.base_branch, packet.proposal.changed_paths)

        parent = earlier or base
        text = _message(packet, permit.packet_digest)

        def find_branch() -> str | None:
            head = self._forge.head(repo, name)
            if head is None or head == parent:
                return head
            if self._ours(repo, head, parent, text) and self._forge.contains(repo, head, base, patch):
                return head
            raise PolicyError("foreign_commit", "the branch holds a commit that this workflow did not make")

        def make_branch() -> str:
            self._forge.create_branch(repo, name, base)
            return base

        self._effect(permit_digest, "branch", [task.digest()], find_branch, make_branch)

        def find_commit() -> str | None:
            head = find_branch()
            if head is None:
                raise PolicyError("branch_missing", "the branch was deleted; a person has to decide")
            return head if head != parent else None

        def still_permitted() -> None:
            with self._c._journal.transaction() as tx:
                self._live(tx, permit_digest)

        def make_commit() -> str:
            pull = self._own_pull(repo, name, task.digest())
            if pull is None and opened is not None:
                raise PolicyError("pull_closed", "the pull request is no longer open; a person has to look")
            if pull is not None and not pull.draft:
                raise PolicyError("pull_not_draft", "a person took the pull request over, so its branch stays")
            if pull is not None and pull.base != permit.base_branch:
                raise PolicyError("base_changed", "somebody pointed the pull request at another branch")
            return self._forge.commit(repo, name, parent, base, patch, text, still_permitted)

        head = self._effect(permit_digest, "commit", [permit.packet_digest], find_commit, make_commit)

        def find_pull() -> str | None:
            pull = self._own_pull(repo, name, task.digest())
            if pull is not None and not pull.draft and earlier is None:
                raise PolicyError("pull_not_draft", "the new pull request is no draft; a person has to look")
            return None if pull is None else str(pull.number)

        def open_pull() -> str:
            title, body = _line(task.title, 200), _body(packet, permit.packet_digest)
            return str(self._forge.open_draft(repo, name, permit.base_branch, title, body))

        number = int(self._effect(permit_digest, "pull", [task.digest()], find_pull, open_pull))
        if earlier is not None:
            tag = f"<!-- gefi-notice:{digest([task.digest(), permit.packet_digest])} -->"
            words = f"Revised. The branch now holds packet `{permit.packet_digest}`.\n\n{tag}"

            def find_notice() -> str | None:
                return "sent" if any(tag in body for body in self._forge.comments(repo, number)) else None

            def send_notice() -> str:
                self._forge.comment(repo, number, words)
                return "sent"

            # A forge accepts the same comment twice, so an unanswered one is never sent again.
            self._effect(permit_digest, "notice", [permit.packet_digest], find_notice, send_notice, repeatable=False)
        return Published(number, name, head)

    # Review and CI come back -------------------------------------------------------------------------------------

    def intake(self, task_id: str) -> tuple[str, Feedback]:
        """Read checks and reviews of the published commit. Returns the digest and the summary.

        Nothing is kept if the pull request changed while it was read."""
        c, forge, policy = self._c, self._forge, self._policy
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            packet = self._current(tx, row, row["packet_digest"])
            commit, number = self._done(tx, task_id, "commit"), self._done(tx, task_id, "pull")
            sent = tx.sql.execute(
                "SELECT 1 FROM effects WHERE key = ? AND status = 'done'", (_key("commit", [row["packet_digest"]]),)
            ).fetchone()
        if commit is None or number is None or sent is None:
            raise PolicyError(ReasonCode.CONFLICT, "this packet is not published")
        repo = packet.task.repo
        pull = self._own_pull(repo, branch_of(packet.task.digest()), packet.task.digest())
        if pull is None or pull.number != int(number):
            raise PolicyError("pull_closed", "the pull request is no longer open; a person has to look")
        if pull.head_sha != commit:
            raise PolicyError("foreign_commit", "the pull request holds a commit that this workflow did not make")
        if policy is not None and (policy.repo.casefold(), policy.base_branch) != (repo.casefold(), pull.base):
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the required checks are for another repository or branch")
        checks, reviews = forge.checks(repo, commit), forge.reviews(repo, pull.number)
        found = classify(policy, checks, commit) if policy else []
        failed = tuple(self._explain(run) for result, run in found if result.status == "failed" and run)
        # Only people whom the owner named count: a stranger could otherwise use up the attempts. A writer's or the
        # workflow's own opinion does not count, and neither does one about an older commit.
        said = verdicts(reviews, commit, {forge.identity.casefold(), packet.proposal.proposer.id.casefold()})
        by = {
            word: tuple(sorted(_line(who) for who, verdict in said.items() if verdict == word))
            for word in said.values()
        }
        asked, approved = by.get("changes_requested", ()), by.get("approved", ())
        state = forge.pull_state(repo, pull.number)
        if (state.open, state.branch, state.base) != (True, pull.branch, pull.base):
            raise PolicyError("pull_closed", "the pull request was closed or redirected while it was read")
        if state.head_sha != commit:
            raise PolicyError("foreign_commit", "the pull request got another commit while it was read")
        clear = bool(found) and all(result.status == "passed" for result, _ in found) and not reviews.problem
        with c._journal.transaction() as tx:
            row = c._begin(tx, task_id)
            self._current(tx, row, packet.digest())
            feedback = Feedback(
                task_id=task_id,
                repo=repo,
                base_branch=pull.base,
                pull_number=pull.number,
                head_sha=commit,
                outcome="revise" if failed or asked else "person_decides" if clear else "waiting",
                policy_digest=tx.put(policy.canonical()) if policy else None,
                checks=tuple(result for result, _ in found),
                other_failures=tuple(_line(name) for name in other_failures(policy, checks))[:100],
                unread=tuple(
                    f"{what}/{seen.problem}"
                    for what, seen in (("checks", checks), ("reviews", reviews))
                    if seen.problem
                ),
                requests=checks.requests + reviews.requests,
                failed_checks=failed[:100],
                changes_requested_by=asked[:100],
                independent_approvals=len(approved),
                approved_by=approved[:100],
                integration=forge.integration,
                read_at=c._stamp(tx.now),
            )
            identity = tx.put(feedback.canonical())
            c._note(tx, row, "feedback_read", SERVICE, [identity])
            return identity, feedback

    def revise(self, feedback_digest: str, lease: Lease) -> TaskView:
        """Go back to writing because of feedback about the current commit. This uses up the attempt."""
        c = self._c
        with c._journal.transaction() as tx:
            feedback = c._load(tx, Feedback, feedback_digest)
            row = c._begin(tx, lease.task_id)
            if row["state"] != State.AWAITING_HUMAN or feedback.task_id != lease.task_id:
                raise PolicyError(ReasonCode.CONFLICT, "the feedback is not about a packet that waits for a person")
            if feedback.head_sha != self._done(tx, lease.task_id, "commit"):
                raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the feedback is about an older commit")
        if feedback.outcome != "revise":
            raise PolicyError(ReasonCode.CONFLICT, "the feedback asks for no change")
        codes = [reason.code for reason in feedback.failed_checks]
        codes += ["changes_requested"] * len(feedback.changes_requested_by)
        return c.revise(lease, _line(f"Feedback on pull request {feedback.pull_number}: {', '.join(codes)}"))

    # Internals ---------------------------------------------------------------------------------------------------

    def _current(self, tx: Transaction, row: Any, packet_digest: str | None) -> ReviewPacket:
        if row["state"] != State.AWAITING_HUMAN or packet_digest is None:
            raise PolicyError(ReasonCode.CONFLICT, f"a task that is {row['state']} has no packet to publish")
        if packet_digest != row["packet_digest"]:
            raise PolicyError(ReasonCode.IDENTITY_MISMATCH, "the packet changed since it was read")
        return self._c._load(tx, ReviewPacket, packet_digest)

    def _live(self, tx: Transaction, permit_digest: str) -> tuple[PublicationPermit, ReviewPacket]:
        """The permit as it is now. This is checked again before every effect."""
        c = self._c
        row = tx.sql.execute("SELECT * FROM permits WHERE digest = ? AND kind = ?", (permit_digest, KIND)).fetchone()
        if row is None:
            raise PolicyError("permit_unknown", "no such permit")
        if row["withdrawn"]:
            raise PolicyError("permit_withdrawn", "the permit was withdrawn")
        permit = c._load(tx, PublicationPermit, permit_digest)
        if tx.moment >= parse_timestamp(permit.expires_at):
            raise PolicyError(ReasonCode.EXPIRED, "the permit has expired")
        return permit, self._current(tx, c._begin(tx, permit.task_id), permit.packet_digest)

    @staticmethod
    def _done(tx: Transaction, task_id: str, kind: str, besides: str = "") -> str | None:
        """Result of the newest finished effect of this kind, other than the one with the key `besides`."""
        row = tx.sql.execute(
            "SELECT result FROM effects WHERE task_id = ? AND kind = ? AND status = 'done' AND key != ?"
            " ORDER BY token DESC LIMIT 1",
            (task_id, kind, besides),
        ).fetchone()
        return None if row is None else str(row["result"])

    def _effect(
        self,
        permit_digest: str,
        kind: str,
        parts: Sequence[str],
        find: Callable[[], str | None],
        act: Callable[[], str],
        *,
        repeatable: bool = True,
    ) -> str:
        c, key = self._c, _key(kind, parts)
        with c._journal.transaction() as tx:
            permit, _ = self._live(tx, permit_digest)
            row = c._row(tx, permit.task_id)
            known = tx.sql.execute("SELECT * FROM effects WHERE key = ?", (key,)).fetchone()
            if known is not None:
                if known["status"] == "done":
                    return str(known["result"])
                if known["status"] == "started" and tx.now < known["deadline"]:
                    raise PolicyError("effect_in_progress", "another worker may be doing this now")
                if known["tries"] >= MAX_TRIES:
                    raise PolicyError("effect_in_doubt", f"the {kind} did not succeed; a person has to look")
            token = tx.next_token()
            tx.sql.execute(
                "INSERT INTO effects VALUES (?, ?, ?, ?, ?, 'started', ?, 1, NULL) ON CONFLICT (key) DO UPDATE SET"
                " status = 'started', token = excluded.token, deadline = excluded.deadline, tries = tries + 1",
                (key, permit.task_id, kind, row["attempt"], token, tx.now + EFFECT_SECONDS),
            )
            c._note(tx, row, f"{kind}_started", SERVICE, [key, token])
        c._fault(f"{kind}:started")
        sent = known is not None
        try:
            result = find()
            if result is None:
                if sent and not repeatable:
                    raise PolicyError("effect_in_doubt", f"the {kind} may have been sent; it is not sent again")
                result = act()
        except Exception as error:
            with c._journal.transaction() as tx:
                tx.sql.execute(
                    "UPDATE effects SET status = 'in_doubt' WHERE key = ? AND token = ? AND status = 'started'",
                    (key, token),
                )
                code = error.code if isinstance(error, GefiModelError) else "forge_error"
                c._note(tx, c._row(tx, permit.task_id), f"{kind}_in_doubt", SERVICE, [key, token, code])
            if isinstance(error, GefiModelError):
                raise
            raise GefiModelError("forge_error", f"the forge did not confirm the {kind}") from error
        c._fault(f"{kind}:sent")
        with c._journal.transaction() as tx:
            updated = tx.sql.execute(
                "UPDATE effects SET status = 'done', result = ? WHERE key = ? AND token = ? AND status = 'started'",
                (result, key, token),
            )
            if updated.rowcount != 1:
                raise PolicyError("late_result", "another worker took over this effect")
            row = c._row(tx, permit.task_id)
            mock = c._mock(row, self._forge.integration)
            tx.sql.execute("UPDATE tasks SET mock = ? WHERE task_id = ?", (mock, permit.task_id))
            c._note(tx, row, f"{kind}_done", SERVICE, [key, result])
        c._fault(f"{kind}:recorded")
        return result

    def _ours(self, repo: str, head: str, parent: str, text: str) -> bool:
        info = self._forge.commit_info(repo, head)
        return (info.author, info.parent, info.message.strip()) == (self._forge.identity, parent, text.strip())

    def _own_pull(self, repo: str, branch: str, task_digest: str) -> Pull | None:
        """The open pull request of this task. The marker is only text, so author and branch have to agree with it."""
        found = [pull for pull in self._forge.pulls(repo) if pull.branch == branch]
        if not found:
            return None
        if len(found) > 1 or found[0].author != self._forge.identity or marker(task_digest) not in found[0].body:
            raise PolicyError("foreign_pull", "another pull request uses this branch")
        return found[0]

    def _no_overlap(self, repo: str, branch: str, base: str, paths: tuple[str, ...]) -> None:
        for pull in self._forge.pulls(repo):
            if pull.branch != branch and pull.base == base and any_overlap(paths, list(pull.paths)):
                raise PolicyError(
                    "overlapping_work",
                    "another open pull request changes the same files; a person decides which goes first",
                    detail={"pull": pull.number},
                )

    def _explain(self, check: CheckRun) -> FailureReason:
        try:
            return self._analyst(check)
        except Exception:  # noqa: BLE001 - the check failed whether or not somebody can say why
            return plain_failure(check)


def _key(kind: str, parts: Sequence[str]) -> str:
    return digest([KIND, kind, *parts])


def _line(text: str, limit: int = 500) -> str:
    """One line without control characters, and without anything a forge would treat as markup or a mention."""
    words = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return words.replace("@", "(at)").replace("<", "(").replace(">", ")").replace("#", "no. ")[:limit] or "unnamed"


def _message(packet: ReviewPacket, packet_digest: str) -> str:
    task = packet.task
    return (
        f"{_line(task.title, 72)}\n\nGefi-Task: {task.digest()}\nGefi-Packet: {packet_digest}\n"
        f"Gefi-Patch: {packet.proposal.candidate.patch_digest}\n"
    )


def _body(packet: ReviewPacket, packet_digest: str) -> str:
    """Facts of the packet only. The task's own text may come from an issue, so it is not repeated here."""
    lines = [
        "This draft was prepared by the supervised engineering workflow. A person reads it, approves it and merges.",
        "",
        f"- Task: `{packet.task.task_id}`",
        f"- Base: `{packet.task.base_sha}`",
        f"- Packet: `{packet_digest}`",
        f"- Integration: `{packet.integration}`",
        f"- Files: {len(packet.proposal.changed_paths)}",
        f"- Tests of the candidate: {sum(t.outcome == 'passed' for t in packet.execution.tests)} of"
        f" {len(packet.test_manifest.test_ids)} passed",
        f"- Failed attempts before this one: {len(packet.failed_attempts)}",
        "",
        "Not established:",
        *(f"- `{reason.code}`: {reason.message}" for reason in packet.qualification_blockers),
        "",
        marker(packet.task.digest()),
    ]
    return "\n".join(lines)
