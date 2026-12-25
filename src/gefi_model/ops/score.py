"""A static scorecard from the event ledger. It holds counts, times and costs, and no content."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Literal

from gefi_model.contracts.common import Integration
from gefi_model.ops.contracts import Cost, CostRates, OpsEvent, Score, Scorecard, Total, Usage
from gefi_model.ops.events import Run, history

Dimension = Literal["all", "task", "model", "role", "build"]
_KEYS: dict[Dimension, Callable[[Run], str]] = {
    "all": lambda run: "all",
    "task": lambda run: run.correlation.task_id,
    "model": lambda run: run.started.model_id or "none",
    "role": lambda run: run.started.role,
    "build": lambda run: run.started.build,
}
_ENERGY_UNIT = 3_600_000_000  # millijoules in a kilowatt-hour
_TIME_UNIT = 3_600_000  # milliseconds in an hour


def _total(values: Iterable[int | None]) -> Total:
    listed = list(values)
    known = [value for value in listed if value is not None]
    return Total(known=sum(known), missing=len(listed) - len(known))


def _divide_up(value: int, unit: int) -> int:
    return -(-value // unit)


def _cost(energy: Total, machine: Total, review: Total, hosted: Total, rates: CostRates | None) -> Cost:
    parts = (
        ("energy", energy, rates and rates.energy_microusd_per_kwh, _ENERGY_UNIT),
        ("machine", machine, rates and rates.machine_microusd_per_hour, _TIME_UNIT),
        ("reviewer", review, rates and rates.reviewer_microusd_per_hour, _TIME_UNIT),
        ("hosted", hosted, 1, 1),
    )
    # Without a rate a cost is missing, unless the measured amount is zero.
    missing = tuple(name for name, total, rate, _ in parts if total.missing or (rate is None and total.known))
    if missing:
        return Cost(microusd=None, missing=missing)  # type: ignore[arg-type]
    return Cost(microusd=sum(_divide_up(t.known * (rate or 0), unit) for _, t, rate, unit in parts), missing=())


def _score(dimension: Dimension, key: str, runs: list[Run], accepted: set[str], rates: CostRates | None) -> Score:
    usage = [run.finished.usage if run.finished else Usage() for run in runs]
    tasks = {run.correlation.task_id for run in runs}
    review = _total(item.reviewer_ms for run in runs for item in run.reviews)
    energy, machine, hosted = (
        _total(u.energy_mj for u in usage),
        _total(u.machine_ms for u in usage),
        _total(u.hosted_microusd for u in usage),
    )
    return Score(
        dimension=dimension,
        key=key,
        tasks=len(tasks),
        accepted_tasks=len(tasks & accepted),
        attempts=len(runs),
        unsuccessful_attempts=sum(run.finished is not None and run.finished.outcome != "succeeded" for run in runs),
        open_attempts=sum(run.finished is None for run in runs),
        queue_ms=_total(u.queue_ms for u in usage),
        inference_ms=_total(u.inference_ms for u in usage),
        test_ms=_total(u.test_ms for u in usage),
        machine_ms=machine,
        review_ms=review,
        energy_mj=energy,
        hosted_microusd=hosted,
        cost=_cost(energy, machine, review, hosted, rates),
    )


def scorecard(events: list[OpsEvent], rates: CostRates | None = None) -> Scorecard:
    """`events` must come from `EventLedger.events`, which checks the chain first."""
    runs = list(history(events).values())
    accepted = {
        event.correlation.task_id
        for event in events
        if event.correlation and event.body.kind == "task_closed" and event.body.decision == "accepted"
    }
    rows = [_score("all", "all", runs, accepted, rates)]
    for dimension, key_of in _KEYS.items():
        if dimension != "all":
            groups: dict[str, list[Run]] = {}
            for run in runs:
                groups.setdefault(key_of(run), []).append(run)
            rows += [_score(dimension, key, groups[key], accepted, rates) for key in sorted(groups)]
    whole = rows[0]
    reason: Literal["no_accepted_task", "cost_incomplete"] | None = None
    if not whole.accepted_tasks:
        reason = "no_accepted_task"
    elif whole.cost.microusd is None:
        reason = "cost_incomplete"
    unit = None if reason else _divide_up(whole.cost.microusd or 0, whole.accepted_tasks)
    return Scorecard(
        integration=Integration.MOCK if not runs or any(run.mock for run in runs) else Integration.INTEGRATED,
        events=len(events),
        first_seq=events[0].seq if events else 1,
        head=events[-1].digest() if events else None,
        rates_digest=rates.digest() if rates else None,
        rows=tuple(rows),
        cost_per_accepted_task=unit,
        unit_cost_unavailable=reason,
    )
