"""A published task for tests: a small real Git repository, the local forge, and GitHub's API over it. Mock."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import factories
from harness import FIXTURE_AUTHOR, MANIFEST, Clock, Harness, diff, make_task

from gefi_model.adapters.github.forge import ForgeGrant, GitHubForge, NamedReviewer
from gefi_model.adapters.mocks import TemplatePlanner
from gefi_model.adapters.mocks.forge import LocalForge
from gefi_model.adapters.mocks.github_api import REPOSITORY_ID, FakeGitHub
from gefi_model.config import Settings
from gefi_model.contracts import Task, format_timestamp
from gefi_model.controller.documents import CheckPolicy, RequiredCheck
from gefi_model.controller.publication import PublicationDesk, Published
from gefi_model.errors import GefiModelError
from gefi_model.ports import CheckRun, Forge

SOURCE = f"{factories.SCOPE}/round.ts"
SECOND = "halfEven(x, 2)"


def product(folder: Path) -> tuple[Path, str]:
    clone = folder / "clone"
    (clone / SOURCE).parent.mkdir(parents=True)
    (clone / SOURCE).write_text("export const r = Math.round(x);\n")
    (clone / "README.md").write_text("one\n")
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    for command in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "base")):
        subprocess.run(["git", "-C", clone, *who, *command], check=True, capture_output=True)
    head = subprocess.run(["git", "-C", clone, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return clone, head.stdout.strip()


SANDBOX = "example-owner/workflow-sandbox"


def forge_grant(**changes: object) -> ForgeGrant:
    facts = {
        "purpose": "test_repository", "repo": SANDBOX, "repository_id": REPOSITORY_ID, "account": "gefi-workflow",
        "base_branch": "main", "max_writes": 100,
        "reviewers": (NamedReviewer(login="Reader", account_id=41),), "granted_by": factories.HUMAN,
        "granted_at": format_timestamp(Clock().now), "expires_at": format_timestamp(Clock().now + timedelta(days=7)),
    }  # fmt: skip
    return ForgeGrant(**facts | changes)  # type: ignore[arg-type]


ACTIONS = "app:15368"


def check_policy(repo: str = SANDBOX, *required: RequiredCheck, **changes: object) -> CheckPolicy:
    facts = {
        "repo": repo, "base_branch": "main", "revision": 1, "set_by": factories.HUMAN,
        "required": required or (RequiredCheck(name="unit", source=ACTIONS),), "set_at": format_timestamp(Clock().now),
    }  # fmt: skip
    return CheckPolicy(**facts | changes)  # type: ignore[arg-type]


def unit(status: Any, log: bytes = b"", **facts: Any) -> CheckRun:
    """The one check that the policy of a test asks for."""
    return CheckRun("unit", status, log, **{"source": ACTIONS} | facts)


class Workflow:
    """`forge` is what other people see and do. `port` is what the workflow uses: the same, or GitHub's API over it."""

    def __init__(self, folder: Path, kind: str = "local") -> None:
        repo = SANDBOX if kind == "github" else "GenerativeFinance/gefi"
        self.h = Harness(folder / "journal.sqlite3", Clock(), settings=Settings(allowed_repos=(repo,)))
        clone, self.base = product(folder)
        self.task: Task = make_task(attempts=3).model_copy(update={"base_sha": self.base, "repo": repo})
        self.forge = LocalForge.from_commit(self.task.repo, clone, self.base, folder / "forge.git")
        self.github = FakeGitHub(self.forge)
        self.policy: CheckPolicy | None = check_policy(repo)
        self.port: Forge = self.forge
        if kind == "github":
            self.port = GitHubForge(forge_grant(), self.github, now=self.h.clock, sleep=lambda seconds: None)

    @property
    def desk(self) -> PublicationDesk:
        return PublicationDesk(self.h.controller, self.port, policy=self.policy)

    def ready(self, new: str = "halfEven(x)", task: Task | None = None) -> str:
        """Drive the task to a packet that waits for a person. Returns the packet's digest."""
        c, task = self.h.controller, task or self.task
        try:
            c.view(task.task_id)
        except GefiModelError:
            c.submit(task)
            c.scope(task.task_id)
            c.plan(task.task_id, TemplatePlanner(MANIFEST.test_ids, self.h.clock), MANIFEST)
            self.h.authorize(task.task_id)
        lease = c.acquire(task.task_id, factories.WRITER)
        return self.write(lease, new)

    def write(self, lease, new: str) -> str:  # type: ignore[no-untyped-def]
        c = self.h.controller
        c.propose(lease, diff(new=new), FIXTURE_AUTHOR)
        c.run_tests(lease, self.h.executor)
        c.review(lease.task_id, self.h.evaluator)
        view = c.hand_off(lease.task_id)
        assert view.packet_digest is not None
        return view.packet_digest

    def permit(self, packet: str, task_id: str = "task-1", seconds: int = 3600) -> str:
        return self.desk.permit(task_id, factories.HUMAN, packet_digest=packet, seconds=seconds)

    def publish(self, packet: str) -> Published:
        return self.desk.publish(self.permit(packet))

    def file(self, commit: str) -> str:
        shown = subprocess.run(
            ["git", "-C", self.forge.repository, "show", f"{commit}:{SOURCE}"], check=True, capture_output=True
        )
        return shown.stdout.decode()


def refused(code: str, action, *arguments, **named) -> None:  # type: ignore[no-untyped-def]
    import pytest

    with pytest.raises(GefiModelError) as error:
        action(*arguments, **named)
    assert error.value.code == code
