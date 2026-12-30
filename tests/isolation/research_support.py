"""Invented datasets, one immutable signed grant per parent, and a mock offline backend."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from isolation.world import NOW, World, stamp

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.contracts import Principal
from gefi_model.policy.broker import Caller
from gefi_model.policy.grants import RESEARCH_SCOPE_PATH
from gefi_model.policy.ledger import AuditCheckpoint
from gefi_model.policy.research import (
    DatasetGeneration,
    StudyAction,
    StudyAuthority,
    StudyParent,
    StudyPlan,
    StudyScope,
    StudyUse,
)
from gefi_model.runner.boundary import GuestResult, GuestSpec, StopReason, TestDouble
from gefi_model.runner.images import Image, ImageRegistry, tree_digest
from gefi_model.runner.research import StudyCommand, StudyRunner

ALL: tuple[StudyUse, ...] = ("inspect", "derive", "fit", "evaluate", "export", "retain")
OUTPUT = b'{"value":"55.25"}'
COMPANY = Caller(Principal(kind="agent", id="company-agent"), "company-session")
FUND = Caller(Principal(kind="agent", id="fund-agent"), "fund-session")


def answer(spec: GuestSpec, stop: StopReason) -> GuestResult:
    if reason := stop():
        return GuestResult(reason, None)
    if (spec.inputs / "checkpoint.json").exists():
        assert (spec.inputs / "checkpoint.json").read_bytes() == OUTPUT
    return GuestResult("exited", 0, log=b"mock private log", artifacts={"result.json": OUTPUT})


class ResearchDesk:
    def __init__(self, path: Path) -> None:
        self.path, self.world = path, World(path / "policy")
        self.world.start()
        self.image = path / "image"
        self.image.mkdir()
        (self.image / "example").write_text("synthetic research image", encoding="utf-8")
        self.image_digest = tree_digest(self.image)
        self.images = ImageRegistry({"mock": Image(self.image_digest, "synthetic_fixture", None)}, {"mock": self.image})
        self.rights: dict[str, frozenset[StudyUse]] = {}
        self.data: dict[str, bytes] = {}
        self.reads: list[str] = []
        self.issued = 0

    def command(self, action: StudyAction) -> StudyCommand:
        return StudyCommand(action, "mock", ("/program", action))

    def plan(
        self,
        *,
        count: int = 1,
        action: StudyAction = "derive",
        retain: bool = False,
        tenant: str = "company",
        caller: Caller = COMPANY,
        expires_at: int = NOW + 600,
        permissions: tuple[StudyUse, ...] = ALL,
        final_permissions: tuple[StudyUse, ...] | None = None,
        max_rows: int = 5_000,
        final_role: str = "input",
        budget: dict[str, int] | None = None,
    ) -> StudyPlan:
        wanted = self.command(action)
        environment = wanted.environment(self.image_digest, TestDouble.name)
        task = f"experiment-{tenant}"
        parents = []
        for number in range(count):
            selected = final_permissions if number == count - 1 and final_permissions is not None else permissions
            raw = canonical_bytes([{"private": f"{tenant}-secret", "price": str(number + 1)}])
            generation = digest([tenant, number])
            identity = DatasetGeneration.model_validate(
                {
                    "dataset": f"prices-{number}",
                    "generation": generation,
                    "content_sha256": sha256_hex(raw),
                    "role": final_role if number == count - 1 else "input",
                    "rows": len(json.loads(raw)),
                }
            )
            scope = StudyScope(
                tenant=tenant,
                purpose="chart-research",
                parent=identity,
                environment=environment,
                permissions=selected,
                max_rows=max_rows,
            )
            self.data[generation], self.rights[scope.identity()] = raw, frozenset(selected)
            self.issued += 1
            body = self.world.grant_body()
            body.update(
                grant_id=f"research-grant-{self.issued}",
                task_id=task,
                task_digest=scope.identity(),
                principal=caller.principal.to_wire(),
                session=caller.session,
                capabilities=["repo_read"],
                read_paths=[RESEARCH_SCOPE_PATH],
                write_paths=[],
                commands=[],
                expires_at=stamp(expires_at),
                budget={**body["budget"], **(budget or {})},
            )
            body["limits"]["read_bytes"] = 1024 * 1024
            parents.append(StudyParent(grant=self.world.register(body), scope=scope))
        return StudyPlan(
            action=action,
            task=task,
            tenant=tenant,
            purpose="chart-research",
            environment=environment,
            parents=tuple(parents),
            retain=retain,
        )

    def allowed(self, scope: StudyScope) -> frozenset[StudyUse]:
        return self.rights.get(scope.identity(), frozenset())

    def read(self, identity: DatasetGeneration, max_bytes: int) -> bytes:
        self.reads.append(identity.generation)
        return self.data[identity.generation][: max_bytes + 1]

    def authority(self, *, checkpoint: AuditCheckpoint | None = None) -> StudyAuthority:
        host = self.world.ledger
        return StudyAuthority(host, checkpoint=checkpoint or host.audit_checkpoint(), current_rights=self.allowed)

    def runner(
        self,
        plan: StudyPlan,
        *,
        answer_with: Callable[[GuestSpec, StopReason], GuestResult] = answer,
        state: str = "runner",
        **changes: Any,
    ) -> StudyRunner:
        return StudyRunner(
            **{
                "authority": self.authority(),
                "backend": TestDouble(answer_with),
                "images": self.images,
                "command": self.command(plan.action),
                "state": self.path / state,
                "read": self.read,
                "synthetic_fixtures": True,
                **changes,
            }
        )
