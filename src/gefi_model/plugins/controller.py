"""`gefi-model task` and `gefi-model intake`."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from gefi_model.adapters.github import (
    GitHubReader,
    HttpsTransport,
    IntakeSnapshot,
    snapshot_issue,
    task_from_snapshot,
)
from gefi_model.adapters.github.forge import ForgeGrant
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.canonical import canonical_bytes, strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import AcceptanceCriterion, Capability, ContractRegistry, ModelIdentity, Principal, Task
from gefi_model.controller import Controller, Journal, TaskView
from gefi_model.controller.documents import CONTROLLER_CONTRACTS
from gefi_model.controller.export import export_packet
from gefi_model.controller.independence import IndependenceAnswer
from gefi_model.controller.team import TeamDesk
from gefi_model.controller.trace import SpecialistTrace
from gefi_model.errors import ContractError, GefiModelError, ReasonCode
from gefi_model.plugins import Command, Plugin
from gefi_model.ports import TestManifest


def _human(name: str) -> Principal:
    return Principal(kind="human", id=name)


def _show(view: TaskView) -> None:
    emit(asdict(view))


def _task_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)

    def add(name: str, text: str, *arguments: str) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text)
        for argument in arguments:
            if argument.startswith("--"):
                sub.add_argument(argument, required=True)
            else:
                sub.add_argument(argument)
        return sub

    add("submit", "record a task document", "file").add_argument("--snapshot", help="snapshot it was made from")
    add("scope", "check limits and ownership", "task_id")
    add("plan", "make a plan from the template (a mock planner)", "task_id").add_argument(
        "--manifest", required=True, help="JSON file with test_ids and protected files"
    )
    permit = add(
        "authorize", "permit work on one exact plan", "task_id", "--operator", "--plan-digest", "--manifest-digest"
    )
    permit.add_argument("--model", help="JSON file with the exact identity of the one model that may propose")
    assign = add("assign", "name the specialist agents that write and review a plan", "task_id", "--operator")
    assign.add_argument("--member", action="append", default=[], help="SPECIALIST=AGENT; repeat for each of them")
    add("team", "show the team, its opinions and what is still open", "task_id")
    answer = add("answer", "answer the conditions that specialists escalated", "task_id", "--operator", "--proposal")
    answer.add_argument("--condition", action="append", default=[], help="every open condition; repeat as needed")
    answer.add_argument("--reason", required=True)
    answer.add_argument("answer", choices=["go-on", "stop"])
    add("status", "show one task or all").add_argument("task_id", nargs="?")
    add("cancel", "stop a task", "task_id", "--operator", "--reason")
    add("export", "write the review packet to a new directory", "task_id", "--out")
    decide = add("decide", "accept or reject a packet", "task_id", "--operator", "--packet-digest", "--base-sha")
    decide.add_argument("--reason", required=True)
    decide.add_argument("verdict", choices=["accept", "reject"])
    add("recover", "apply expired leases and deadlines")
    add("verify", "check the journal's integrity and print its head").add_argument(
        "--head", help="a head that you noted earlier; refuses a journal that does not contain it"
    )
    add("void", "end every permission given until now, for example after a restored backup", "--operator", "--reason")
    add("log", "print a task's events", "task_id")


def _read[M: BaseModel](kind: type[M], name: str, what: str) -> M:
    try:
        return kind.model_validate_json(canonical_bytes(strict_loads(read_document(name))))
    except ValidationError as failure:
        first = failure.errors(include_url=False, include_input=False)[0]
        raise ContractError(ReasonCode.INVALID_FIELD, f"{what}: {first['msg']}") from None


def _run_task(args: argparse.Namespace, settings: Settings) -> int:
    journal = Journal(settings.state_dir / "controller.sqlite3")
    try:
        controller = Controller(journal, settings, operators=frozenset(settings.operators))
        _dispatch(args, controller, journal)
    finally:
        journal.close()
    return 0


def _dispatch(args: argparse.Namespace, controller: Controller, journal: Journal) -> None:
    registry = ContractRegistry((Task, IntakeSnapshot))
    match args.action:
        case "submit":
            task = registry.parse(read_document(args.file))
            snapshot = registry.parse(read_document(args.snapshot)) if args.snapshot else None
            if not isinstance(task, Task) or not (snapshot is None or isinstance(snapshot, IntakeSnapshot)):
                raise ContractError(ReasonCode.UNKNOWN_SCHEMA, "expected a task, and optionally a snapshot")
            _show(controller.submit(task, snapshot))
        case "scope":
            _show(controller.scope(args.task_id))
        case "plan":
            manifest = _read(TestManifest, args.manifest, "test manifest")
            _show(controller.plan(args.task_id, TemplatePlanner(manifest.test_ids), manifest))
        case "authorize":
            model = _read(ModelIdentity, args.model, "model") if args.model else None
            shown = (args.plan_digest, args.manifest_digest)
            _show(controller.authorize(args.task_id, _human(args.operator), *shown, model=model))
        case "assign":
            pairs = [member.partition("=") for member in args.member]
            if len({name for name, _, _ in pairs}) != len(pairs) or not all(agent for _, _, agent in pairs):
                raise ContractError(ReasonCode.INVALID_FIELD, "a member is SPECIALIST=AGENT, each specialist once")
            try:
                members = {name: Principal(kind="agent", id=agent) for name, _, agent in pairs}
            except ValidationError:
                raise ContractError(ReasonCode.INVALID_FIELD, "an agent needs a plain name") from None
            emit(TeamDesk(controller).assign(args.task_id, _human(args.operator), members).to_wire())
        case "team":
            team, now = TeamDesk(controller).look(args.task_id)
            open_now = None if now is None else {**asdict(now), "opinions": [o.to_wire() for o in now.opinions]}
            emit({"team": team.to_wire(), "standing": open_now})
        case "answer":
            go_on = args.answer == "go-on"
            asked = (args.task_id, _human(args.operator), args.proposal, tuple(args.condition))
            emit(TeamDesk(controller).answer(*asked, go_on=go_on, reason=args.reason).to_wire())
        case "status":
            views = (controller.view(args.task_id),) if args.task_id else controller.tasks()
            emit([asdict(view) for view in views])
        case "cancel":
            _show(controller.cancel(args.task_id, _human(args.operator), args.reason))
        case "export":
            packet, patch = controller.packet(args.task_id)
            files = export_packet(packet, patch, Path(args.out))
            emit({"packet_digest": packet.digest(), "files": [str(f) for f in files]})
        case "decide":
            _show(
                controller.decide(
                    args.task_id,
                    _human(args.operator),
                    packet_digest=args.packet_digest,
                    base_sha=args.base_sha,
                    accept=args.verdict == "accept",
                    reason=args.reason,
                )
            )
        case "recover":
            emit([asdict(view) for view in controller.recover()])
        case "verify":
            emit({"ok": True, **journal.verify(args.head)})
        case "void":
            controller.void(_human(args.operator), args.reason)
            emit({"ok": True, **journal.verify()})
        case "log":
            controller.view(args.task_id)
            emit(journal.events(args.task_id))


def _intake_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", default="GenerativeFinance/gefi")
    parser.add_argument("--issue", type=int, required=True)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--operator", required=True)
    parser.add_argument("--path", action="append", default=[], help="path a writer may change; repeat as needed")
    parser.add_argument("--test", action="append", default=[], required=True, help="test ID that must pass")
    parser.add_argument("--risk", choices=["low", "medium", "high"], default="medium")
    parser.add_argument("--allow-linked-pull", action="store_true")
    parser.add_argument("--out", type=Path, required=True, help="new directory for task.json and snapshot.json")


def _run_intake(args: argparse.Namespace, settings: Settings) -> int:
    """The only command that uses the network: GET requests to api.github.com."""
    reader = GitHubReader(HttpsTransport(), settings.allowed_repos)
    snapshot = snapshot_issue(reader, args.repo, args.issue, args.branch)
    writing = (Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE) if args.path else ()
    criteria: list[Any] = [
        AcceptanceCriterion(criterion_id=f"test-{n}", statement="The named test passes", check="test", test_id=test)
        for n, test in enumerate(args.test, start=1)
    ]
    criteria.append(AcceptanceCriterion(criterion_id="human", statement="A person accepts it", check="human"))
    task = task_from_snapshot(
        snapshot,
        operator=_human(args.operator),
        paths=tuple(args.path),
        capabilities=(Capability.REPO_READ, *writing),
        budget=settings.budget_ceiling,
        acceptance=tuple(criteria),
        risk=args.risk,
        now=datetime.now(UTC),
        allow_linked_pull=args.allow_linked_pull,
    )
    try:
        args.out.mkdir(parents=True)
    except FileExistsError:
        raise GefiModelError(ReasonCode.CONFLICT, "the output directory already exists") from None
    (args.out / "task.json").write_bytes(task.canonical())
    (args.out / "snapshot.json").write_bytes(snapshot.canonical())
    emit({"task_id": task.task_id, "task_digest": task.digest(), "snapshot_digest": snapshot.digest()})
    return 0


PLUGIN = Plugin(
    name="controller",
    owner="workspace",
    contracts=(IntakeSnapshot, ForgeGrant, *CONTROLLER_CONTRACTS, SpecialistTrace, IndependenceAnswer),
    commands=(
        Command("task", "run the engineering controller", _task_arguments, _run_task),
        Command("intake", "read a GitHub issue into a task (uses the network)", _intake_arguments, _run_intake),
    ),
)
