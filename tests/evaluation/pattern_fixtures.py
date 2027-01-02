"""Public deterministic bars and independently specified synthetic scenarios."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Literal

from gefi_model.evaluation.patterns.recognition import Annotation
from gefi_model.evaluation.patterns.records import Bar, Kind, Market, Rules
from gefi_model.evaluation.patterns.study_spec import Costs, Member, Plan, Tape, Variant, tape_identity

PIN = "cc38353703a7134e98afc50ff41cb3a9e31203db"
EPOCH = 2_208_988_800
STEP = 3600


def market(asset: Literal["equity", "fx", "commodity", "rate"] = "equity") -> Market:
    return Market(
        id=asset,
        asset=asset,
        unit={
            "equity": "USD_ticks",
            "fx": "EUR_USD_ticks",
            "commodity": "USD_per_bbl_ticks",
            "rate": "bond_USD_per_100_par_ticks",
        }[asset],
        step_seconds=STEP,
        epoch=EPOCH,
        source="synthetic_fixture",
    )


def prices(
    target: Market,
    closes: Iterable[int],
    *,
    scale: int = 1,
    offset: int = 0,
    wide: int = 1,
) -> Iterator[Bar]:
    for at, close in enumerate(closes, offset):
        yield Bar(
            market=target.id,
            unit=target.unit,
            slot=at,
            observed_at=target.close_time(at),
            revision="first",
            open=close * scale,
            high=(close + wide) * scale,
            low=(close - wide) * scale,
            close=close * scale,
            volume=100,
        )


def false_break(target: Market) -> tuple[tuple[Bar, ...], tuple[Annotation, ...]]:
    rows = list(prices(target, [10_000] * 9 + [10_300, 10_000, 10_001, 10_000, 10_001, 10_000]))
    if target.asset == "fx":
        rows = [bar.model_copy(update={"volume": None}) for bar in rows]
    else:
        rows[9] = rows[9].model_copy(update={"volume": 400})
    expected: tuple[tuple[int, Kind], ...] = ((9, "breakout"), (9, "volume_confirmation"), (10, "false_breakout"))
    labels = tuple(
        Annotation(
            market=target.id,
            step_seconds=target.step_seconds,
            kind=kind,
            direction="up",
            observable_slot=at,
        )
        for at, kind in expected
        if target.asset != "fx" or kind != "volume_confirmation"
    )
    return tuple(rows), labels


def sustained_volume(target: Market) -> tuple[tuple[Bar, ...], tuple[Annotation, ...]]:
    # One isolated spike is a hard negative. The two later changes persist by construction.
    sizes = [100] * 22 + [250] * 17 + [35] * 15
    sizes[14] = 400
    rows = tuple(
        bar.model_copy(update={"volume": size})
        for bar, size in zip(prices(target, [10_000] * len(sizes)), sizes, strict=True)
    )
    return rows, (
        Annotation(market=target.id, step_seconds=target.step_seconds, kind="volume_regime_shift",
                   direction="up", observable_slot=24),
        Annotation(market=target.id, step_seconds=target.step_seconds, kind="volume_regime_shift",
                   direction="down", observable_slot=41),
    )  # fmt: skip


def pivot_path(*, invert: bool = False) -> list[int]:
    highs = [10_000] * 8 + [
        10_100,
        10_500,
        10_800,
        10_600,
        10_400,
        10_200,
        10_000,
        10_200,
        10_400,
        10_600,
        10_770,
        10_680,
        10_470,
        10_450,
        10_400,
    ]
    return [20_000 - v for v in highs] if invert else highs


def generated(target: Market, length: int, *, dirty: bool = True) -> Iterator[Bar]:
    """Synthetic paths with deterministic sub-cost moves, shocks and observed missingness."""
    close = 10_000
    offset = ("equity", "fx", "commodity", "rate").index(target.asset)
    for slot in range(length):
        phase = (slot + offset * 9) % 181
        before = close
        close += -3 if phase % 11 in {0, 1} else 2
        if phase in (40, 100):
            close += 120 if phase == 40 else -120
        if dirty and slot > 60 and (slot + offset * 7) % 313 == 0:
            continue
        state: Literal["priced", "halt", "illiquid", "split", "roll"] = "priced"
        if dirty and slot > 65:
            if (slot + offset) % 499 == 0:
                state = "split" if target.asset == "equity" else "roll" if target.asset == "commodity" else "halt"
            elif (slot + offset * 5) % 541 == 0:
                state = "illiquid"
        volume = None if target.asset == "fx" else 0 if dirty and slot % 647 == 75 else 100 + phase % 7
        yield Bar(
            market=target.id,
            unit=target.unit,
            slot=slot,
            observed_at=target.close_time(slot),
            revision="first",
            state=state,
            open=before,
            high=max(before, close) + 1,
            low=min(before, close) - 1,
            close=close,
            volume=volume,
        )


def register(tapes: tuple[Tape, ...], length: int) -> Plan:
    costs = Costs(fee_bps_per_side=12, slippage_bps_per_side=9, financing_bps_yearly=280, borrow_bps_yearly=360)
    fold = (length - 30) // 5
    started = fold + 3
    return Plan(
        universe=tuple(
            Member(
                market=tape.market,
                tape_sha256=tape_identity(tape),
                first_slot=tape.bars[0].slot,
                last_slot=tape.bars[-1].slot,
                costs=costs if tape.market.asset != "rate" else None,
            )
            for tape in tapes
        ),
        sealed_market="rate",
        family="breakout",
        variants=(Variant(id="compact", rules=Rules()), Variant(id="wide", rules=Rules(lookback=12))),
        horizons=(2, 4),
        train_bars=fold,
        embargo_bars=3,
        first_test=started,
        stop_test=started + 4 * fold,
        fold_bars=fold,
        outcome_cutoff=tapes[0].market.close_time(length - 1),
        minimum_train=3,
        block_size=2,
        seed=327,
        resamples=2400,
    )


def study(length: int, *, dirty: bool = True) -> tuple[Plan, tuple[Tape, ...]]:
    markets = (market("equity"), market("fx"), market("commodity"), market("rate"))
    tapes = tuple(Tape(m, tuple(generated(m, length, dirty=dirty))) for m in markets)
    return register(tapes, length), tapes
