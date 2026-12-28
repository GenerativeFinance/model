"""`gefi-model specialists`: session 6's specialist runtime behind the controller's port.

This file joins the two, which the modules themselves must not do. It loads no model. Whoever builds the runtime hands
in how a model is chosen and lent. Without that, `offline` says that there is none, and every question ends in an
abstention that a person sees.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Refusal, check_seal
from gefi_model.adapters.inference.profiling.canon import digest as tagged_digest
from gefi_model.canonical import canonical_bytes, digest, strict_loads
from gefi_model.cli import emit, read_document
from gefi_model.config import Settings
from gefi_model.contracts import Integration, ModelIdentity
from gefi_model.contracts.common import format_timestamp
from gefi_model.controller.peers import PROPOSE_PATCH
from gefi_model.errors import ContractError, GefiModelError, ReasonCode
from gefi_model.plugins import Command, Plugin
from gefi_model.ports import Assigned, Specialist, SpecialistAnswer, SpecialistRequest
from gefi_model.routing import specialists
from gefi_model.routing.dispatch import dispatch, never
from gefi_model.routing.finance import Router
from gefi_model.routing.finance_routers import RuleRouter
from gefi_model.routing.runtime import SCHEMA, Cancel, Session, SpecialistRuntime

Record = dict[str, Any]
BINDINGS = Path("profiles/specialists.json")
TOOLS: Mapping[str, Record] = {PROPOSE_PATCH["name"]: PROPOSE_PATCH}
"""Tools whose definition the controller knows. A permit can name no other."""


class _Watched(Cancel):
    """The runtime checks its cancel after every event, on the thread that called it. That is when the desk is asked."""

    def __init__(self, wanted: Callable[[], bool]) -> None:
        super().__init__()
        self._wanted = wanted

    def check(self) -> None:
        if not self._wanted():
            self()
        super().check()


class RuntimeSpecialists:
    """`ports.Specialists` over `SpecialistRuntime`."""

    def __init__(
        self,
        runtime: SpecialistRuntime,
        *,
        router: Router | None = None,
        tools: Mapping[str, Record] = TOOLS,
        integration: Integration = Integration.MOCK,
    ) -> None:
        self._runtime, self._tools = runtime, dict(tools)
        self._router = router or RuleRouter(refuse=never)
        self.integration = integration

    def offered(self) -> tuple[Specialist, ...]:
        now = self._runtime.now()
        found = []
        for (name, version), binding in sorted(self._runtime.bindings.items()):
            if binding["status"] != "rehearsal":
                continue
            try:
                receipts = self._runtime.receipts(name, version)
            except GefiModelError:
                receipts = {}
            found.append(
                Specialist(
                    specialist_id=name,
                    version=version,
                    area=binding["area"],
                    binding_digest=specialists.binding_digest(binding),
                    model_tokens=binding["limits"]["max_total_tokens"],
                    wall_seconds=-(-binding["limits"]["max_wall_ms"] // 1000),
                    open_evaluations=tuple(specialists.open_evaluations(binding, receipts, now)),
                )
            )
        return tuple(found)

    def assign(self, text: str, paths: tuple[str, ...], permitted: frozenset[tuple[str, str]]) -> Assigned:
        found = dispatch(text, self._runtime.bindings, self._router, allowed=lambda *key: key in permitted, paths=paths)
        return Assigned(
            state=found["state"],
            why=f"{found['by']}:{found['why']}",
            digest=found["digest"],
            specialist_id=found["specialist_id"],
            candidates=tuple(found["candidates"]),
        )

    def ask(self, request: SpecialistRequest, wanted: Callable[[], bool]) -> SpecialistAnswer:
        binding = self._runtime.bindings.get((request.specialist_id, request.version))
        if binding is None:
            raise Refusal("specialist_unknown")
        if unknown := sorted(set(request.tools) - set(self._tools)):
            raise Refusal(f"tool_undefined:{unknown[0]}")
        project = _project(request.project)
        asked = specialists.request(
            binding,
            request.text,
            request_id=request.request_id,
            project=project,
            data_class=_label(request.data_class),
            facts={"files": request.files},
            sources=[
                specialists.source(
                    item.source_id,
                    item.kind,
                    item.text,
                    project=project,
                    data_class=_label(item.data_class),
                    as_of=item.as_of,
                    priority=1 if item.optional else None,
                )
                for item in request.sources
            ],
            tools=[self._tools[name] for name in request.tools if name in binding["tools"]],
            numeric_result=request.figure,
            author_weights=request.author_weights,
        )
        result = check_seal(self._runtime.run(asked, cancel=_Watched(wanted)), SCHEMA)
        if result["request_digest"] != tagged_digest(specialists.REQUEST_SCHEMA, asked):
            raise ContractError("specialist_result_of_other_request", "the result does not answer this request")
        if result["executed"] is not False or result["authoritative"] is not False:
            raise ContractError("specialist_result_claims_authority", "a specialist only proposes")
        model = result["model"]
        return SpecialistAnswer(
            request_id=request.request_id,
            specialist_id=result["specialist"]["id"],
            version=result["specialist"]["version"],
            binding_digest=result["specialist"]["binding_digest"],
            state=result["state"],
            reasons=tuple(result["reasons"]),
            model=None
            if model is None
            else ModelIdentity(
                model_id=model["route_id"],
                revision=model["profile_digest"],
                weights_digest=model["weight_digest"],
                runtime="specialist-runtime",
            ),
            model_tokens=result["usage"]["model_tokens"],
            integration=Integration(result["integration"]),
            document=canonical_bytes(result),
        )


def _label(data_class: str) -> str:
    """Made-up data is as open as public data. The runtime knows no separate class for it."""
    return "public" if data_class == "synthetic" else data_class


def _project(repo: str) -> str:
    """The runtime allows no slash and no dot in a name, and two repositories must not read the same without them.
    GitHub ignores capitals."""
    return f"repo-{digest(repo.lower())[:32]}"


def _no_model(*_: Any) -> AbstractContextManager[Session]:
    raise Refusal("no_routes")


def _choose_none(*_: Any) -> Record:
    return {"status": "abstain", "routes": [], "abstention": ["no_routes"], "considered": [], "digest": "0" * 64}


def read_bindings(path: Path = BINDINGS) -> dict[tuple[str, str], Record]:
    return specialists.validate_set(strict_loads(read_document(str(path))))


def offline(bindings: Mapping[tuple[str, str], Record]) -> RuntimeSpecialists:
    """All the checks and no model."""
    return RuntimeSpecialists(
        SpecialistRuntime(
            bindings, choose=_choose_none, connect=_no_model, now=lambda: format_timestamp(datetime.now(UTC))
        )
    )


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--bindings", type=Path, default=BINDINGS)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="specialists, their limits and the evaluations that are still open")
    assign = actions.add_parser("assign", help="show who would get a task; nothing is asked")
    assign.add_argument("text")
    assign.add_argument("--path", action="append", default=[], help="file of the task; repeat as needed")
    assign.add_argument("--permit", action="append", default=[], required=True, help="SPECIALIST@VERSION; repeat")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    service = offline(read_bindings(args.bindings))
    if args.action == "list":
        emit(
            {
                "integration": "mock",
                "model_available": False,
                "specialists": [
                    {**vars(item), "open_evaluations": list(item.open_evaluations)} for item in service.offered()
                ],
            }
        )
        return 0
    pairs = [name.partition("@") for name in args.permit]
    if not all(version for _, _, version in pairs):
        raise ContractError(ReasonCode.INVALID_FIELD, "a specialist is SPECIALIST@VERSION")
    found = service.assign(args.text, tuple(args.path), frozenset((name, version) for name, _, version in pairs))
    emit({**vars(found), "candidates": list(found.candidates)})
    return 0


PLUGIN = Plugin(
    name="specialists",
    owner="workspace",
    commands=(Command("specialists", "specialists of the local runtime, and who would get a task", _arguments, _run),),
)
