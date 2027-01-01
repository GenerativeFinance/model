"""Public synthetic trajectories with independently scheduled descriptive labels."""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Literal

from gefi_model.canonical import digest
from gefi_model.routing.regimes.candidates import Settings
from gefi_model.routing.regimes.experiment import Fold, Label, Study, Tape, dataset_identity
from gefi_model.routing.regimes.features import PPM, Aux, FeaturePlan, Market, Point, ReferenceReturn, Regime

EPOCH = 2_208_988_800
STEP = 3600
LABEL_SOURCE = digest("synthetic-v1 independently declared episode schedule")
SCHEDULE: tuple[Regime, ...] = ("range", "trend", "volatile")


def fixture(length: int = 180, *, late_suffix: bool = False) -> tuple[Study, tuple[Tape, ...]]:
    specs: tuple[tuple[str, str, Literal["equity", "fx", "commodity", "rate"]], ...] = (
        ("equity", "east", "equity"),
        ("oil", "energy", "commodity"),
        ("bond", "rates", "rate"),
        ("sterling", "west", "fx"),
        ("sealed", "east", "equity"),
    )
    tapes = tuple(_tape(name, venue, asset, i, length, late_suffix) for i, (name, venue, asset) in enumerate(specs))
    plan = Study(
        features=FeaturePlan(window=8),
        settings=Settings(),
        folds=(
            Fold(
                id="development",
                learn_start=0,
                calibration_start=length * 2 // 5,
                test_start=length * 3 // 5,
                test_stop=length * 4 // 5,
            ),
            Fold(
                id="held_time",
                learn_start=length // 5,
                calibration_start=length * 3 // 5,
                test_start=length * 4 // 5,
                test_stop=length,
                held_time=True,
            ),
        ),
        held_market="sealed",
        held_venue="west",
        dataset_sha256=dataset_identity(tapes),
        seed=514,
    )
    return plan, tapes


def _tape(
    name: str,
    venue: str,
    asset: Literal["equity", "fx", "commodity", "rate"],
    offset: int,
    length: int,
    late_suffix: bool,
) -> Tape:
    rng = random.Random(1903 + offset)  # noqa: S311 - fixed synthetic generator
    market = Market(
        id=name,
        venue=venue,
        asset=asset,
        source_sha256=digest(["synthetic-market", name]),
        epoch=EPOCH,
        cadence_seconds=STEP,
    )
    price = 1_000_000 + 260_000 * offset
    points = []
    labels = []
    for slot in range(length):
        block = slot // 12
        state = SCHEDULE[(block + offset) % len(SCHEDULE)]
        closed = market.close_at(slot)
        labels.append(Label(slot=slot, state=state, available_at=closed + 20, source_sha256=LABEL_SOURCE))
        if state == "trend":
            step = (1 if block % 2 else -1) * (950 + 100 * offset) + rng.randint(-120, 120)
        elif state == "volatile":
            step = (-1 if slot % 2 else 1) * rng.randint(3100, 6700)
        else:
            step = (1 if slot % 2 else -1) * rng.randint(75, 420)
        if late_suffix and slot >= length * 4 // 5:
            step += 120_000
        # An unlabelled jump tests whether the candidates detect a departure from training support.
        if (name, slot) == ("sealed", length - 15):
            step += 90_000
        price = price * (1_000_000 + step) // 1_000_000
        absent = name in {"sealed", "sterling"} and slot % 27 in {1, 2}
        if absent and slot % 27 == 1:
            continue
        aux = Aux(
            available_at=closed,
            peer_returns_ppm=(step // 2, -step // 3, 250),
            spread_bps=(8 if state == "volatile" else 3) + offset,
            short_bps=230 + offset,
            long_bps=310 + offset + rng.randint(-4, 4),
        )
        points.append(
            Point(
                slot=slot,
                available_at=closed + (10 if name == "sterling" and slot % 39 == 0 else 0),
                close=None if absent else price,
                volume=None if name == "sterling" else 1000 + rng.randint(-100, 100),
                tradable=not absent,
                aux=aux,
            )
        )
    return Tape(market, tuple(points), tuple(labels))


def transfer_fixture(length: int = 360) -> tuple[Study, tuple[Tape, ...]]:
    """Signed-rate, price-scale and liquidity differences with a reserved FX structural break."""
    plan, tapes = fixture(length)
    held_start = plan.folds[-1].test_start
    changed = []
    for tape in tapes:
        points = []
        prior = None
        for point in tape.points:
            assert point.aux is not None
            slot, close = point.slot, point.close
            shifted = slot >= (held_start + length) // 2
            bump = (30_000 if slot % 2 else -30_000) if tape.market.id == "sterling" and shifted else 0
            scale = 100 if tape.market.asset == "equity" else 1
            priced = close * scale * (PPM + bump) // PPM if close is not None else None
            move = (close - prior) * PPM // prior if close is not None and prior is not None else 0
            prior = close
            peer = f"peer_{tape.market.asset}"
            reference = ReferenceReturn(
                market=peer,
                source_sha256=digest(["synthetic_reference", peer]),
                start_at=tape.market.close_at(slot - 1),
                end_at=tape.market.close_at(slot),
                return_ppm=move // 2 + (slot * 51 % 81) - 40,
            )
            # Bond prices are positive even when the companion curve carries negative yields.
            basis = -90 if tape.market.asset == "rate" else 150
            curve = "bond_2y10y" if tape.market.asset == "rate" else "proxy_2y10y"
            term = 24 + slot % 8 - (38 if tape.market.id == "sealed" and shifted else 0)
            aux = point.aux.model_copy(
                update={
                    "short_bps": basis,
                    "long_bps": basis + term,
                    "curve_id": curve,
                    "reference": reference,
                }
            )
            points.append(point.model_copy(update={"close": priced, "aux": aux}))
        labels = tuple(
            item.model_copy(
                update={"state": SCHEDULE[(item.slot + 1) % 3], "weak": True, "source_sha256": digest("weak_proxy")}
            )
            if item.slot % 11 == 0
            else item
            for item in tape.labels
        )
        changed.append(replace(tape, points=tuple(points), labels=labels))
    data = tuple(changed)
    settings = plan.settings.model_copy(update={"max_z": 12})
    return plan.model_copy(
        update={
            "dataset_sha256": dataset_identity(data),
            "features": FeaturePlan(window=8, extended=True),
            "settings": settings,
        }
    ), data
