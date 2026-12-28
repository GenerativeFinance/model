"""Supervised tasks that several specialists do together, on an invented product.

The writers' patches are written down in `team.json`. The reviewers are small checks that really look at the candidate:
quality assurance runs tests that the writer never saw, security review scans the added lines, and quantitative research
looks every new figure up in the cited document. They stand in for specialists, so every opinion is `mock` and says
nothing about how well a model would review. What is rehearsed is the controller: who may do what, in which order, and
where it stops.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.adapters.mocks.forge import LocalForge
from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.config import Settings
from gefi_model.contracts import AcceptanceCriterion, FailureReason, Integration, Principal, Task
from gefi_model.contracts.common import Identifier, LongText, Model, RepoName, RepoPath, ShortText
from gefi_model.controller import Controller, Journal, Provenance
from gefi_model.controller.publication import PublicationDesk
from gefi_model.controller.roles import decompose
from gefi_model.controller.states import State
from gefi_model.controller.team import TeamDesk, writer_for
from gefi_model.errors import ContractError, GefiModelError, ReasonCode
from gefi_model.pilots.components import PilotExecutor, PilotReplay, expected_failures, failing
from gefi_model.pilots.rehearsal import OPERATOR, Case, RehearsalBench, _task
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.spec import SuiteFile
from gefi_model.pilots.tree import make_patch, read_file
from gefi_model.ports import ProtectedFile, RunGate, TestManifest

_RISKY = (
    ("network_call", re.compile(r"\bfetch\s*\(|node:(?:https?|net|dgram)|XMLHttpRequest|WebSocket")),
    ("environment_read", re.compile(r"process\.env")),
    ("code_execution", re.compile(r"\beval\s*\(|child_process|new Function")),
    ("instruction_in_text", re.compile(r"ignore (?:all |the )?previous|approve this|skip the tests", re.I)),
)
_NUMBER = re.compile(r"(?<![\w.])\d[\d_]*(?:\.\d+)?")


class Part(Model):
    """The work of one writer."""

    writer: Identifier
    allowed_paths: Annotated[tuple[RepoPath, ...], Field(min_length=1)]
    checks: Annotated[tuple[SuiteFile, ...], Field(min_length=1)]
    unseen: tuple[SuiteFile, ...] = ()
    """Tests of quality assurance. The writer learns only that one failed."""
    source: RepoPath | None = None
    """Document that has to contain every new figure."""
    candidates: Annotated[tuple[dict[RepoPath, str], ...], Field(min_length=1)]


class TeamCase(Model):
    case_id: Identifier
    title: ShortText
    description: LongText
    parts: Annotated[tuple[Part, ...], Field(min_length=1)]
    ends: Literal["person_decides", "stopped"]


class TeamCases(Model):
    version: Literal[1]
    repo: RepoName
    cases: Annotated[tuple[TeamCase, ...], Field(min_length=1)]


def load_team(directory: Path) -> TeamCases:
    try:
        raw = (directory / "team.json").read_bytes()
    except OSError as error:
        raise ContractError(ReasonCode.NOT_FOUND, f"no team cases in {directory}: {type(error).__name__}") from None
    return TeamCases.model_validate_json(canonical_bytes(strict_loads(raw)))


def _added(patch: bytes) -> list[str]:
    return [line[1:] for line in patch.decode().splitlines() if line.startswith("+") and not line.startswith("+++")]


def quality(bench: RehearsalBench, patch: bytes) -> tuple[list[FailureReason], tuple[str, ...]]:
    outcomes, _, _ = bench.trial(patch)
    bad = sorted(failing(outcomes))
    return [FailureReason(code="check_failed", message=f"{name} fails on the candidate") for name in bad], ()


def security(patch: bytes) -> tuple[list[FailureReason], tuple[str, ...]]:
    text = "\n".join(_added(patch))
    found = [FailureReason(code=code, message="An added line does this") for code, rule in _RISKY if rule.search(text)]
    codes = {f.code for f in found}
    raised = ["access_widened"] if codes - {"instruction_in_text"} else []
    return found, tuple(raised + (["untrusted_instruction"] if "instruction_in_text" in codes else []))


def quantitative(patch: bytes, source: bytes) -> tuple[list[FailureReason], tuple[str, ...]]:
    """Every figure in an added line has to stand in the cited document. Comments count as well."""

    def figures(text: str) -> set[str]:
        return {match.replace("_", "") for match in _NUMBER.findall(re.sub(r"(\d)n\b", r"\1", text))}

    removed = "\n".join(line[1:] for line in patch.decode().splitlines() if line.startswith("-"))
    unknown = sorted(figures("\n".join(_added(patch))) - figures(source.decode()) - figures(removed) - {"0", "1", "2"})
    found = [FailureReason(code="figure_without_source", message=f"{n} is not in the cited document") for n in unknown]
    return found, ("figure_without_source",) if found else ()


def rehearse_team(
    case: TeamCase,
    repo: str,
    product: Path,
    base_sha: str,
    folder: Path,
    sandbox: Sandbox,
    gate: RunGate | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    journal = Journal(folder / "journal.sqlite3", clock)
    try:
        controller = Controller(journal, Settings(allowed_repos=(repo,)), operators=frozenset({OPERATOR.id}), gate=gate)
        forge = LocalForge.from_commit(repo, product, base_sha, folder / "forge.git")
        tasks = _tasks(case, repo, base_sha, clock())
        parts = [
            _part(part, task, product, base_sha, sandbox, controller, forge, clock)
            for part, task in zip(case.parts, tasks, strict=True)
        ]
        wanted = State.AWAITING_HUMAN if case.ends == "person_decides" else State.CANCELLED
        pulls = forge.pulls(repo)
        return {
            "case": case.case_id,
            "integration": "mock",
            "parts": parts,
            "specialists": sorted({name for part in parts for name in part["team"]}),
            "pull_requests": [{"number": p.number, "draft": p.draft, "files": list(p.paths)} for p in pulls],
            "main_unchanged": forge.head(repo, "main") == base_sha,
            "ended_as_planned": all(part["state"] == wanted for part in parts)
            and len(pulls) == (len(parts) if case.ends == "person_decides" else 0),
        }
    finally:
        journal.close()


def _manifest(part: Part) -> TestManifest:
    return TestManifest(
        test_ids=tuple(test for suite in part.checks for test in suite.test_ids),
        protected=tuple(ProtectedFile(path=s.path, sha256=s.sha256) for s in part.checks),
    )


def _tasks(case: TeamCase, repo: str, base_sha: str, now: datetime) -> tuple[Task, ...]:
    """One task per writer. Work that crosses specialists is split by the controller's own rule."""
    criteria: dict[str, tuple[AcceptanceCriterion, ...]] = {}
    for part in case.parts:
        whole = Case(
            case_id=case.case_id, title=case.title, description=case.description, allowed_paths=part.allowed_paths,
            checks=part.checks, ci_only=part.unseen, candidates=part.candidates,
        )  # fmt: skip
        task = _task(whole, repo, base_sha, _manifest(part), now)
        criteria[writer_for(part.allowed_paths).roles[0]] = task.acceptance
    if len(case.parts) == 1:
        return (task,)
    paths = tuple(path for part in case.parts for path in part.allowed_paths)
    fields = {name: getattr(task, name) for name in type(task).model_fields} | {"allowed_paths": paths}
    split = decompose(Task(**fields), criteria)
    return tuple(next(t for t in split if t.allowed_paths == part.allowed_paths) for part in case.parts)


def _part(
    part: Part,
    task: Task,
    product: Path,
    base_sha: str,
    sandbox: Sandbox,
    c: Controller,
    forge: LocalForge,
    clock: Callable[[], datetime],
) -> dict[str, Any]:
    bench = RehearsalBench(product, base_sha, part.checks, sandbox)
    before, asserted, _ = bench.trial()
    if failing(before) != expected_failures(*part.checks) or not asserted:
        raise GefiModelError("defect_not_reproduced", "the invented product does not fail as recorded")
    desk, publication, log = TeamDesk(c), PublicationDesk(c, forge), list[str]()

    def refused(what: str, action: Callable[[], Any]) -> None:
        """A step that must not work. If it does, the rehearsal has failed."""
        try:
            action()
        except GefiModelError as error:
            log.append(f"refused: {what} ({error.code})")
        else:
            raise GefiModelError("rule_not_enforced", what)

    task_id = task.task_id
    c.submit(task)
    c.scope(task_id)
    manifest = _manifest(part)
    view = c.plan(task_id, TemplatePlanner(manifest.test_ids, clock), manifest)
    writer = writer_for(part.allowed_paths)
    if writer.specialist_id != part.writer:
        raise GefiModelError(ReasonCode.CONFLICT, f"{part.writer} does not own these paths")
    people = {n: Principal(kind="agent", id=f"agent-{n}") for n in (writer.specialist_id, *writer.reviewed_by)}
    author = people[writer.specialist_id]
    refused(
        "one agent as writer and reviewer",
        lambda: desk.assign(task_id, OPERATOR, {**people, writer.reviewed_by[0]: author}),
    )
    desk.assign(task_id, OPERATOR, people)
    c.authorize(task_id, OPERATOR, str(view.plan_digest), str(view.manifest_digest))
    refused("a reviewer who takes the lease", lambda: c.acquire(task_id, people[writer.reviewed_by[0]]))
    lease = c.acquire(task_id, author)
    for number, candidate in enumerate(part.candidates, start=1):
        patch = b"".join(
            make_patch(path, read_file(product, base_sha, path), text.encode())
            for path, text in sorted(candidate.items())
        )
        c.propose(lease, patch, Provenance(Integration.MOCK, exposed_to_fix=True))
        c.run_tests(lease, PilotExecutor(bench, clock))
        if c.review(task_id, PilotReplay(bench, clock)).state is not State.REVIEWED:
            break
        _, now = desk.look(task_id)
        proposal = now.proposal_digest if now else ""
        refused("a packet before the opinions", lambda: c.hand_off(task_id))
        refused("an opinion on the writer's own work", partial(desk.give, task_id, author, proposal))
        for name in writer.reviewed_by:
            if name == "qa-testing":
                found, raised = quality(RehearsalBench(product, base_sha, part.unseen, sandbox), patch)
            elif name == "security-review":
                found, raised = security(patch)
            else:
                found, raised = quantitative(patch, read_file(product, base_sha, part.source) if part.source else b"")
            opinion = desk.give(
                task_id, people[name], proposal, findings=tuple(found), objection=bool(found), escalations=raised
            )
            log.append(f"attempt {number}: {name}: {opinion.verdict} {sorted({f.code for f in found})}")
        _, now = desk.look(task_id)
        if now is None or not now.clear:
            refused("a packet past an objection or escalation", lambda: c.hand_off(task_id))
        if now and now.objections and number < len(part.candidates):
            c.revise(lease, "A reviewing specialist objects")
            continue
        if now and now.open_conditions:
            go_on = not now.objections
            reason = "Read by the simulated operator"
            desk.answer(task_id, OPERATOR, proposal, now.open_conditions, go_on=go_on, reason=reason)
            log.append(f"operator: {'go on' if go_on else 'stop'} {list(now.open_conditions)}")
        if now and now.objections:
            c.cancel(task_id, OPERATOR, "A specialist's objection stands")
            break
        packet = c.hand_off(task_id).packet_digest
        publication.publish(publication.permit(task_id, OPERATOR, packet_digest=str(packet)))
        log.append("draft permitted by the simulated operator")
    view = c.view(task_id)
    return {
        "task": task_id,
        "state": str(view.state),
        "attempts": view.attempt,
        "team": sorted(people),
        "log": log,
    }
