"""Independent annotations, causal resampling and event-level accuracy."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable, Iterator
from fractions import Fraction
from typing import Annotated, TypedDict

from pydantic import Field

from gefi_model.contracts.common import Digest, Identifier, Model
from gefi_model.evaluation.canonical import EvalError, digest, frac
from gefi_model.evaluation.patterns.detector import check_bar, unavailable
from gefi_model.evaluation.patterns.records import Bar, Direction, Event, Kind, Market, Second, Slot


class Annotation(Model):
    """First admissible publication time comes from the independently declared scenario."""

    market: Identifier
    step_seconds: Second
    kind: Kind
    direction: Direction
    observable_slot: Slot


class Recognition(TypedDict):
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: str | None
    recall: str | None
    false_alarms_per_1000_bars: str | None
    delays_bars: tuple[int, ...]
    evaluated_bars: int
    eligible_bars: int
    abstained_bars: int


def score_events(
    market: Market,
    events: Iterable[Event],
    labels: Iterable[Annotation],
    *,
    families: frozenset[Kind],
    evaluated_bars: int,
    eligible_bars: int,
    tolerance_bars: int,
) -> Recognition:
    """Match each prediction at most once to the earliest compatible prior label."""
    if type(tolerance_bars) is not int or tolerance_bars < 0 or not 0 <= eligible_bars <= evaluated_bars:
        raise EvalError("recognition_denominator_invalid")
    truth: dict[tuple[Kind, Direction], deque[int]] = defaultdict(deque)
    seen: set[tuple[Kind, Direction, int]] = set()
    for label in sorted(labels, key=lambda a: a.observable_slot):
        key = label.kind, label.direction, label.observable_slot
        if (label.market, label.step_seconds) != (market.id, market.step_seconds):
            raise EvalError("recognition_scope_mismatch")
        if label.kind not in families or key in seen:
            raise EvalError("recognition_annotation_invalid")
        seen.add(key)
        truth[label.kind, label.direction].append(label.observable_slot)
    delays = []
    forecasts = 0
    predictions: set[tuple[Kind, Direction, int]] = set()
    for event in sorted(events, key=lambda p: p.published_slot):
        if event.market != market:
            raise EvalError("recognition_scope_mismatch")
        if event.kind not in families:
            continue
        key = event.kind, event.direction, event.published_slot
        if key in predictions:
            raise EvalError("recognition_duplicate_event")
        predictions.add(key)
        forecasts += 1
        pending = truth[event.kind, event.direction]
        while pending and pending[0] < event.published_slot - tolerance_bars:
            pending.popleft()
        if pending and pending[0] <= event.published_slot:
            delays.append(event.published_slot - pending.popleft())
    matched = len(delays)
    false = forecasts - matched
    return Recognition(
        true_positives=matched,
        false_positives=false,
        false_negatives=len(seen) - matched,
        precision=frac(Fraction(matched, forecasts)) if forecasts else None,
        recall=frac(Fraction(matched, len(seen))) if seen else None,
        false_alarms_per_1000_bars=frac(Fraction(1000 * false, evaluated_bars)) if evaluated_bars else None,
        delays_bars=tuple(delays),
        evaluated_bars=evaluated_bars,
        eligible_bars=eligible_bars,
        abstained_bars=evaluated_bars - eligible_bars,
    )


class Aggregated(Model):
    bar: Bar
    constituent_sha256: Annotated[tuple[Digest, ...], Field(min_length=1, max_length=128)]


def resample(market: Market, bars: Iterable[Bar], factor: int) -> tuple[Market, Iterator[Aggregated]]:
    """Aggregate complete, contiguous groups only after the final constituent can be observed."""
    if type(factor) is not int or not 2 <= factor <= 128 or market.step_seconds * factor > 604800:
        raise EvalError("pattern_resampling_factor")
    target = market.model_copy(update={"step_seconds": market.step_seconds * factor})
    return target, _aggregated(market, target, bars, factor)


def _aggregated(market: Market, target: Market, bars: Iterable[Bar], factor: int) -> Iterator[Aggregated]:
    pending: list[Bar] = []
    previous: Bar | None = None
    for row in bars:
        check_bar(market, row)
        if previous is not None and (row.slot <= previous.slot or row.observed_at < previous.observed_at):
            raise EvalError("pattern_bars_out_of_order")
        previous = row
        if pending and (pending[-1].slot + 1 != row.slot or row.slot % factor == 0):
            pending.clear()
        if not pending and row.slot % factor:
            continue
        pending.append(row)
        if len(pending) != factor:
            continue
        slot = row.slot // factor
        observed = max(target.close_time(slot), row.observed_at)
        identities = tuple(b.identity() for b in pending)
        revision = digest(["boundary", factor, list(identities)])
        if any(unavailable(market, b) is not None for b in pending):
            yield Aggregated(
                bar=Bar(
                    market=market.id,
                    unit=market.unit,
                    slot=slot,
                    observed_at=observed,
                    revision=revision,
                    state="missing",
                ),
                constituent_sha256=identities,
            )
        else:
            volumes = [b.volume for b in pending]
            yield Aggregated(
                bar=Bar(
                    market=market.id,
                    unit=market.unit,
                    slot=slot,
                    observed_at=observed,
                    revision=revision,
                    open=pending[0].open,
                    close=row.close,
                    high=max(b.high for b in pending if b.high is not None),
                    low=min(b.low for b in pending if b.low is not None),
                    volume=sum(v for v in volumes if v is not None) if None not in volumes else None,
                ),
                constituent_sha256=identities,
            )
        pending.clear()
