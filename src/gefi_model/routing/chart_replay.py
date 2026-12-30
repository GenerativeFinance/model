"""Offline replay of a synthetic chart proposal. The CLI has no live authorization adapter."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, canonical, strict_loads
from gefi_model.contracts.chart import ChartScope
from gefi_model.contracts.common import DataClass, Integration
from gefi_model.routing.chart import route
from gefi_model.routing.chart_types import ChartRouteAuthority, RouteReference


class FixtureGrants:
    def __init__(self, scope: ChartScope) -> None:
        self._scope = scope

    def dataset(self, project: str, principal: str, dataset: str) -> bool:
        scope = self._scope
        return (project, principal, dataset) == (scope.tenant, scope.principal, scope.dataset.id)

    def operation(self, project: str, principal: str, operation: str) -> bool:
        scope = self._scope
        return (project, principal) == (scope.tenant, scope.principal) and operation.startswith("chart_")


def replay(reference: Path, authority: Path, now: str) -> Record:
    try:
        held = RouteReference.model_validate_json(canonical(strict_loads(reference.read_bytes())))
        allowed = ChartRouteAuthority.model_validate_json(canonical(strict_loads(authority.read_bytes())))
    except (ValidationError, OSError):
        raise Refusal("chart_replay_input_invalid") from None
    if allowed.scope.integration is not Integration.MOCK or allowed.scope.data_class is not DataClass.SYNTHETIC:
        raise Refusal("chart_replay_requires_synthetic")
    return route(held, allowed, FixtureGrants(allowed.scope), now=now).to_wire()
