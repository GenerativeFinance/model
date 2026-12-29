"""Build `gefi.model.plan.v1` from a task and the index: scope, owners, affected tests, unknowns and rollback.

The plan never widens the task. Paths outside `allowed_paths` are named as unknowns, and merge or CI authority files are
refused outright. The task's text is used for search only.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from gefi_model.adapters.repo.overlay import is_test
from gefi_model.adapters.repo.query import Index, Span
from gefi_model.canonical import digest
from gefi_model.contracts import Capability, EvidenceReference, Integration, Plan, Principal, ResourceBudget, Task
from gefi_model.contracts.common import FailureReason, format_timestamp
from gefi_model.contracts.task import PlanStep
from gefi_model.errors import GefiModelError
from gefi_model.ports import RetrievedSource
from gefi_model.retrieval.answer import check_git
from gefi_model.retrieval.search import Retriever

# `Platform / Required` and what defines it belong to GeFi's owners. No plan from here touches them.
PROTECTED, INFORMATIONAL = (".github", "platform/ci"), ("platform/ci/intelligence",)
_SHARES = {"inspect": 10, "change": 50, "verify": 30, "review": 10}


def within(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def _share(budget: ResourceBudget, percent: int) -> ResourceBudget:
    """A part of the budget. Fields with a minimum of one stay at one, and attempts are not divisible."""
    wire = budget.to_wire()
    floor = {"wall_seconds", "cpu_seconds", "memory_mb", "max_processes", "max_attempts"}
    whole = {"memory_mb", "disk_mb", "max_processes", "max_attempts", "output_bytes"}  # limits at a moment, not totals
    return ResourceBudget(
        **{k: v if k in whole else max(1 if k in floor else 0, v * percent // 100) for k, v in wire.items()}
    )


class IndexPlanner:
    """Session 2's `Planner`. It may abstain, and says why."""

    def __init__(self, index: Index, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.index, self.now = index, now

    @property
    def integration(self) -> Integration:
        return self.index.integration

    def _abstain(self, task: Task, revision: int, code: str, message: str) -> Plan:
        return self._plan(task, revision, (), failure=FailureReason(code=code, message=message[:500]))

    def _plan(
        self,
        task: Task,
        revision: int,
        steps: tuple[PlanStep, ...],
        *,
        failure: FailureReason | None = None,
        citations: tuple[EvidenceReference, ...] = (),
        test_ids: tuple[str, ...] = (),
        assumptions: tuple[str, ...] = (),
        unknowns: tuple[str, ...] = (),
    ) -> Plan:
        identity = digest({"task": task.digest(), "index": self.index.meta["digest"], "revision": revision})
        return Plan(
            plan_id=f"plan-{identity[:32]}",
            task_id=task.task_id,
            task_digest=task.digest(),
            base_sha=task.base_sha,
            revision=revision,
            planner=Principal(kind="service", id="gefi-model-index-planner"),
            status="abstained" if failure else "ready",
            failure=failure,
            steps=steps,
            citations=citations,
            test_ids=test_ids,
            assumptions=assumptions,
            unknowns=unknowns,
            rollback="Discard the candidate patch. No step changes the product repository.",
            created_at=format_timestamp(self.now()),
        )

    def plan(self, task: Task, sources: tuple[RetrievedSource, ...], revision: int) -> Plan:
        if task.repo != self.index.repo:
            return self._abstain(task, revision, "repository_not_indexed", task.repo)
        if task.base_sha != self.index.commit:
            return self._abstain(task, revision, "index_stale", f"index is at {self.index.commit}")
        for source in sources:
            where = source.reference.locator
            if hashlib.sha256(source.content).hexdigest() != source.reference.content_sha256:
                return self._abstain(task, revision, "citation_broken", source.reference.reference_id)
            if where.kind == "git" and (where.commit_sha != task.base_sha or where.repo != task.repo):
                return self._abstain(task, revision, "source_stale", source.reference.reference_id)
        try:
            check_git(self.index.git, task.repo, task.base_sha, [s.reference for s in sources])
        except GefiModelError:
            return self._abstain(task, revision, "citation_broken", "A supplied Git citation does not resolve.")
        guarded = [
            p
            for p in task.allowed_paths
            if not within(p, INFORMATIONAL) and (within(p, PROTECTED) or any(within(q, (p,)) for q in PROTECTED))
        ]
        if guarded and Capability.PATCH_PROPOSE in task.capabilities:
            return self._abstain(task, revision, "path_protected", ", ".join(guarded))

        found = Retriever(self.index).find(f"{task.title}\n{task.description}"[:4000], limit=12)
        inside = [s for s in found.spans if not task.allowed_paths or within(s.path, task.allowed_paths)]
        outside = [s for s in found.spans if s not in inside]
        if found.status != "ok" and not sources:
            return self._abstain(task, revision, found.status, found.detail or "no place matches the task")
        if not inside and task.allowed_paths:
            listed = ", ".join(dict.fromkeys(s.path for s in outside))
            return self._abstain(task, revision, "nothing_in_allowed_paths", f"matches lie elsewhere: {listed}")

        targets = [s for s in inside if not is_test(s.path)][:3]
        tests, unknowns = self._tests(targets)
        for span in inside:
            if span.place not in ("canonical", "content"):
                where_to = self.index.file(span.path)[7]
                unknowns.append(
                    f"{span.path} is {span.place}. New work belongs in {where_to or 'the canonical platform'}."
                )
        if outside:
            names = ", ".join(dict.fromkeys(s.path for s in outside))
            unknowns.append(f"Also matches outside the allowed paths, not planned: {names}")
        owners = sorted({str(self.index.file(s.path)[5]) for s in inside if self.index.file(s.path)[5]})
        assumptions = [f"Owner of the affected area per service-ownership.csv: {', '.join(owners)}"] if owners else []
        citations = {s.reference.reference_id: s.reference for s in sources}
        for span in inside:
            reference = self.index.cite(span.path, span.start, span.end, at=self.now()).reference
            citations[reference.reference_id] = reference
        if not tests:
            unknowns.append("The index links no test to this change.")
        for criterion in task.acceptance:
            if criterion.test_id and criterion.test_id not in tests:
                tests.insert(0, criterion.test_id)
        return self._plan(
            task,
            revision,
            self._steps(task, targets, bool(tests)),
            citations=tuple(citations.values())[:256],
            test_ids=tuple(tests[:200]),
            assumptions=tuple(a[:500] for a in assumptions),
            unknowns=tuple(dict.fromkeys(u[:500] for u in unknowns))[:64],
        )

    def _tests(self, targets: list[Span]) -> tuple[list[str], list[str]]:
        """Test files reached by a proven or likely chain, nearest first, and what the graph could not settle."""
        tests: dict[str, int] = {}
        unknowns = []
        for span in targets:
            target = (
                span.path
                if span.name.startswith("(") or span.kind in ("section", "config", "file")
                else f"{span.path}#{span.name}"
            )
            impact = self.index.impact(target, depth=3)
            for item in impact.affected:
                if item["test"] and item["certainty"] != "possible":
                    tests[item["path"]] = min(tests.get(item["path"], 99), item["hops"])
            if impact.truncated:
                unknowns.append(f"Impact of {target} was cut off. More code depends on it than is listed.")
            if impact.unresolved:
                unknowns.append(f"{len(impact.unresolved)} unresolved references may point at {target}.")
        return [p for p, _ in sorted(tests.items(), key=lambda t: (t[1], t[0]))], unknowns

    def _steps(self, task: Task, targets: list[Span], has_tests: bool) -> tuple[PlanStep, ...]:
        have = set(task.capabilities)
        paths = tuple(dict.fromkeys(s.path for s in targets))
        steps: list[PlanStep] = []

        def add(name: str, role: str, objective: str, needs: Capability, scope: tuple[str, ...] = ()) -> None:
            if needs in have:
                before = (steps[-1].step_id,) if steps else ()
                steps.append(
                    PlanStep(
                        step_id=name,
                        role=role,
                        objective=objective,
                        capabilities=(needs,),
                        paths=scope,
                        depends_on=before,
                        budget=_share(task.budget, _SHARES[name]),
                    )
                )

        add(
            "inspect", "repository-analyst", "Read the cited places and confirm the cause.", Capability.REPO_READ, paths
        )
        add("change", "implementer", "Propose one minimal patch.", Capability.PATCH_PROPOSE, tuple(task.allowed_paths))
        what = (
            "Run the listed tests before and after the patch."
            if has_tests
            else "Find a test that fails before the patch."
        )
        add("verify", "test-runner", what, Capability.TEST_EXECUTE)
        add(
            "review",
            "independent-reviewer",
            "Review the patch and evidence under another identity.",
            Capability.REVIEW_WRITE,
        )
        return tuple(steps)
