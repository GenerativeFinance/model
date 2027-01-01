"""Reproducible, public synthetic price paths, execution marks and scenario labels."""

from __future__ import annotations

import random
from collections.abc import Iterator
from fractions import Fraction
from typing import Any

from evaluation.pattern_fixtures import EPOCH, prices

from gefi_model.evaluation.canonical import digest, frac
from gefi_model.evaluation.patterns.campaign import Campaign
from gefi_model.evaluation.patterns.detector import detect, unavailable
from gefi_model.evaluation.patterns.recognition import Annotation, score_events
from gefi_model.evaluation.patterns.records import Bar, BarState, Direction, Kind, Market, Rules
from gefi_model.evaluation.patterns.study_spec import (
    PPM,
    YEAR,
    Costs,
    Execution,
    Member,
    Plan,
    Tape,
    Variant,
    tape_identity,
)

FAMILIES: tuple[Kind, ...] = (
    "breakout",
    "false_breakout",
    "trend",
    "reversal_candidate",
    "volatility_cluster",
    "drawdown",
)
MARKETS = (
    Market(id="equity", asset="equity", unit="usd_tick", step_seconds=86400, epoch=EPOCH, source="synthetic_v1"),
    Market(id="fx", asset="fx", unit="eur_usd_tick", step_seconds=86400, epoch=EPOCH, source="synthetic_v1"),
    Market(id="rates", asset="rate", unit="bond_price_tick", step_seconds=86400, epoch=EPOCH, source="synthetic_v1"),
    Market(
        id="commodity", asset="commodity", unit="usd_bbl_tick", step_seconds=86400, epoch=EPOCH, source="synthetic_v1"
    ),
    Market(
        id="futures", asset="future", unit="index_future_tick", step_seconds=86400, epoch=EPOCH, source="synthetic_v1"
    ),
)
# Price noise in ticks for calm and volatile segments; calendar and liquidity stress periods.
PROFILES = ((12, 72, 131, 173), (8, 24, 317, 293), (6, 40, 211, 193), (25, 115, 97, 101), (18, 110, 157, 109))
VARIANTS = (Variant(id="compact", rules=Rules()), Variant(id="wide", rules=Rules(lookback=12)))


def chart_rows(target: Market, last: int, index: int) -> Iterator[Bar]:
    rng = random.Random(4637 + index)  # noqa: S311 - public seeded generator
    calm, volatile, gap, illiquid = PROFILES[index]
    close = 10_000
    for slot in range(last + 1):
        segment, moment = divmod(slot + 23 * index, 96)
        amplitude = volatile if segment % 4 in (1, 2) else calm
        trend = (12, -9, 0, 0)[(segment + index) % 4]
        jump = amplitude * 4 if moment == 36 else -amplitude * 4 if moment in (37, 72) else 0
        opening = max(6000, close + rng.randint(-amplitude // 2, amplitude // 2))
        close = max(6000, min(18_000, opening + trend + rng.randint(-amplitude, amplitude) + jump))
        if 28 < slot < last and (slot + index) % gap == 0:
            continue
        state: BarState = "priced"
        if 28 < slot < last:
            if target.asset == "future" and slot % 179 == 0:
                state = "roll"
            elif (slot + index) % illiquid == 0:
                state = "illiquid"
        yield Bar(
            market=target.id,
            unit=target.unit,
            slot=slot,
            observed_at=target.close_time(slot),
            revision="first",
            state=state,
            open=opening,
            high=max(opening, close) + 2,
            low=min(opening, close) - 2,
            close=close,
            volume=None if target.asset == "fx" else (index + 1) * (700 + amplitude),
        )


def registered_campaign(length: int) -> tuple[Campaign, tuple[Tape, ...]]:
    tapes = tuple(
        Tape(market, tuple(chart_rows(market, length - 1 - (length // 9 if i == 3 else 0), i)))
        for i, market in enumerate(MARKETS)
    )
    universe = tuple(
        Member(
            market=tape.market,
            tape_sha256=tape_identity(tape),
            first_slot=tape.bars[0].slot,
            last_slot=tape.bars[-1].slot,
            delisted_at=tape.bars[-1].slot if tape.market.asset == "commodity" else None,
            costs=Costs(
                fee_bps_per_side=(8, 5, 6, 14, 8)[i],
                slippage_bps_per_side=(10, 4, 9, 17, 12)[i],
                financing_bps_yearly=(300, 240, 160, 350, 380)[i],
                borrow_bps_yearly=(500, 300, 100, 550, 0)[i],
            )
            if tape.market.asset != "rate"
            else None,
            execution=Execution(
                shortable=tape.market.asset not in ("equity", "commodity"),
                unfillable_slots=tuple(range(33 + i, tape.bars[-1].slot, (61, 127, 89, 47, 53)[i])),
            ),
        )
        for i, tape in enumerate(tapes)
    )
    fold = (length - 30) // 5
    return Campaign(
        families=FAMILIES,
        additional_sealed_markets=("fx",),
        plan=Plan(
            universe=universe,
            sealed_market="futures",
            family=FAMILIES[0],
            variants=VARIANTS,
            horizons=(1, 4),
            primary_baseline="frequency",
            train_bars=fold,
            embargo_bars=3,
            first_test=fold + 3,
            stop_test=fold + 3 + 4 * fold,
            fold_bars=fold,
            outcome_cutoff=MARKETS[0].close_time(length - 1),
            minimum_train=3,
            block_size=3,
            seed=115,
            resamples=3840,
        ),
    ), tapes


def recognition_study() -> list[dict[str, Any]]:
    flat = [10_000] * 13
    rising = [10_000 + 40 * i for i in range(13)]
    scenarios: tuple[tuple[Kind, Direction, int, list[int]], ...] = (
        ("breakout", "up", 13, [*flat, 10400, 10401, 10400]),
        ("false_breakout", "up", 14, [*flat, 10400, 10000, 10000]),
        ("trend", "up", 8, [*rising, 10520, 10560, 10600]),
        ("reversal_candidate", "down", 13, [*rising, 10000, 10000, 10000]),
        ("volatility_cluster", "neutral", 15, [*flat, 10400, 10000, 10400]),
        ("drawdown", "down", 13, [*flat, 9500, 9499, 9500]),
    )
    results = []
    for market in MARKETS:
        for variant in VARIANTS:
            for kind, direction, slot, closes in scenarios:
                for positive in (True, False):
                    bars = tuple(prices(market, closes if positive else [10_000] * len(closes)))
                    labels = (
                        (Annotation(market=market.id, step_seconds=market.step_seconds, kind=kind,
                                    direction=direction, observable_slot=slot),)
                        if positive else ()
                    )  # fmt: skip
                    result = detect(market, variant.rules, bars)
                    score = score_events(
                        market,
                        result.events,
                        labels,
                        families=frozenset((kind,)),
                        evaluated_bars=result.rows,
                        eligible_bars=result.eligible,
                        tolerance_bars=4,
                    )
                    results.append(
                        {
                            "market": market.id,
                            "family": kind,
                            "variant": variant.id,
                            "scenario": "scripted_event" if positive else "flat_control",
                            "tape_sha256": tape_identity(Tape(market, bars)),
                            "annotation_sha256": digest([label.to_wire() for label in labels]),
                            "score": {**score, "delays_bars": list(score["delays_bars"])},
                        }
                    )
    return results


def leaked_oracle(campaign: Campaign, tape: Tape) -> dict[str, Any]:
    """Deliberately let each call see its exit price. This comparison is inadmissible."""
    plan = campaign.plan
    member = next(row for row in plan.universe if row.market.id == tape.market.id)
    assert member.execution is not None
    assert member.costs is not None
    blocked = set(member.execution.unfillable_slots)
    first = plan.stop_test - plan.fold_bars
    horizon = max(plan.horizons)
    bars = {bar.slot: bar for bar in tape.bars}
    gross = net = 0
    compared = violations = 0
    costs = member.costs
    for decision in range(first + (-first % plan.stride), plan.stop_test, plan.stride):
        entry = decision + plan.entry_lag
        exit_slot = entry + horizon
        if (
            entry in blocked
            or exit_slot in blocked
            or any(slot not in bars or unavailable(tape.market, bars[slot]) for slot in range(decision, exit_slot + 1))
        ):
            continue
        a, b = bars[entry], bars[exit_slot]
        if a.open is None or b.open is None or b.observed_at > plan.outcome_cutoff:
            continue
        violations += b.observed_at > bars[decision].observed_at
        compared += 1
        if a.open == b.open:
            continue
        gain = round(Fraction(abs(b.open - a.open) * PPM, a.open))
        carry = costs.financing_bps_yearly + (costs.borrow_bps_yearly if b.open < a.open else 0)
        gross += gain
        net += gain - 200 * (costs.fee_bps_per_side + costs.slippage_bps_per_side)
        net -= round(Fraction(carry * 100 * horizon * tape.market.step_seconds, YEAR))
    return {
        "status": "rejected_target_available_after_decision",
        "scheduled_executable": compared,
        "availability_violations": violations,
        "gross_ppm": frac(Fraction(gross, compared)) if compared else None,
        "net_ppm": frac(Fraction(net, compared)) if compared else None,
    }
