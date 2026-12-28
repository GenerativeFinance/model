"""A controller on a temporary journal with a clock that tests move by hand. All components are mocks."""

from __future__ import annotations

from datetime import datetime, timedelta
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Event
from pathlib import Path

import factories

from gefi_model.adapters.mocks import ScriptedEvaluator, ScriptedExecutor, TemplatePlanner
from gefi_model.config import Settings
from gefi_model.contracts import Capability, Integration, ModelIdentity, Task, parse_timestamp
from gefi_model.controller import Controller, Journal, Lease, Provenance, TaskView
from gefi_model.controller.documents import SpecialistRoster
from gefi_model.controller.independence import IndependenceSource
from gefi_model.controller.states import State
from gefi_model.errors import GefiModelError
from gefi_model.ports import ProtectedFile, TestManifest

PROTECTED = f"{factories.SCOPE}/round.test.ts"
MANIFEST = TestManifest(test_ids=(factories.TEST_ID,), protected=(ProtectedFile(path=PROTECTED, sha256="c" * 64),))
FIXTURE_AUTHOR = Provenance(integration=Integration.MOCK)


class Crash(BaseException):
    """Stands in for a killed process. Not an Exception, so no handler can absorb it."""


class Clock:
    def __init__(self) -> None:
        self.now = parse_timestamp(factories.T0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def diff(path: str = f"{factories.SCOPE}/round.ts", old: str = "Math.round(x)", new: str = "halfEven(x)") -> bytes:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -1 +1 @@\n-export const r = {old};\n+export const r = {new};\n"
    ).encode()


def make_task(task_id: str = "task-1", scope: str = factories.SCOPE, attempts: int = 2) -> Task:
    return factories.task(
        task_id=task_id,
        allowed_paths=(scope,),
        capabilities=(Capability.REPO_READ, Capability.PATCH_PROPOSE, Capability.TEST_EXECUTE),
        budget=factories.budget(max_attempts=attempts),
        sources=(),
    )


class Harness:
    def __init__(self, path: Path, clock: Clock | None = None, settings: Settings | None = None) -> None:
        self.path = path
        self.clock = clock or Clock()
        self.executor: ScriptedExecutor = ScriptedExecutor(clock=self.clock)
        self.evaluator: ScriptedEvaluator = ScriptedEvaluator(clock=self.clock)
        self.settings = settings or Settings(lease_seconds=900)
        self.crash_at: str | None = None
        self.specialists: SpecialistRoster | None = None
        self.independence: IndependenceSource | None = None
        self.open()

    def open(self) -> None:
        """Open the journal again, as a restarted process would."""
        self.journal = Journal(self.path, self.clock)
        self.controller = Controller(
            self.journal,
            self.settings,
            operators=frozenset({factories.HUMAN.id}),
            fault=self._fault,
            specialists=self.specialists,
            independence=self.independence,
        )

    def restart(self) -> None:
        self.journal.close()
        self.crash_at = None
        self.open()

    def _fault(self, point: str) -> None:
        if point == self.crash_at:
            raise Crash(point)

    def to_planned(self, task: Task | None = None) -> TaskView:
        task = task or make_task()
        self.controller.submit(task)
        self.controller.scope(task.task_id)
        return self.controller.plan(task.task_id, TemplatePlanner(MANIFEST.test_ids, self.clock), MANIFEST)

    def authorize(self, task_id: str = "task-1", seconds: int = 7200, model: ModelIdentity | None = None) -> TaskView:
        view = self.controller.view(task_id)
        assert view.plan_digest is not None
        assert view.manifest_digest is not None
        return self.controller.authorize(
            task_id, factories.HUMAN, view.plan_digest, view.manifest_digest, seconds, model
        )

    def to_authorized(self, task: Task | None = None) -> Lease:
        view = self.to_planned(task)
        self.authorize(view.task_id)
        return self.controller.acquire(view.task_id, factories.WRITER)

    def to_awaiting(self, lease: Lease | None = None) -> TaskView:
        lease = lease or self.to_authorized()
        self.controller.propose(lease, diff(), FIXTURE_AUTHOR)
        self.controller.run_tests(lease, self.executor)
        self.controller.review(lease.task_id, self.evaluator)
        return self.controller.hand_off(lease.task_id)

    def decide(self, view: TaskView, *, accept: bool = True) -> TaskView:
        assert view.packet_digest is not None
        return self.controller.decide(
            view.task_id,
            factories.HUMAN,
            packet_digest=view.packet_digest,
            base_sha=factories.BASE_SHA,
            accept=accept,
            reason="Read the packet",
        )

    def resume(self, task_id: str = "task-1") -> TaskView:
        """Drive a task to acceptance from whatever state it is in, the way an operator would after a restart."""
        c = self.controller
        for _ in range(20):
            view = c.view(task_id)
            if view.state is State.RECEIVED:
                c.scope(task_id)
            elif view.state is State.SCOPED:
                c.plan(task_id, TemplatePlanner(MANIFEST.test_ids, self.clock), MANIFEST)
            elif view.state is State.PLANNED:
                self.authorize(task_id)
            elif view.state is State.AUTHORIZED:
                lease = c.acquire(task_id, factories.WRITER)
                c.propose(lease, diff(), FIXTURE_AUTHOR)
                c.release(lease)
            elif view.state is State.PROPOSED:
                lease = c.acquire(task_id, factories.WRITER)
                c.run_tests(lease, self.executor)
                c.release(lease)
            elif view.state is State.TESTED:
                c.review(task_id, self.evaluator)
            elif view.state is State.REVIEWED:
                c.hand_off(task_id)
            elif view.state is State.AWAITING_HUMAN:
                self.decide(view)
            else:
                return view
        raise AssertionError("no progress")


def compete_for_lease(path: str, start: Event, results: Queue[str]) -> None:
    """Runs in its own process with its own connection. Spawned children can import this module, not a test file."""
    contender = Harness(Path(path))
    start.wait()
    try:
        contender.controller.acquire("task-1", factories.WRITER)
        results.put("won")
    except GefiModelError as error:
        results.put(error.code)
