"""A trailing volume proxy must stay descriptive and preserve past publication."""

from __future__ import annotations

from typing import Literal

import pytest
from evaluation.pattern_fixtures import market, sustained_volume

from gefi_model.evaluation.patterns.detector import Detector, detect
from gefi_model.evaluation.patterns.recognition import score_events
from gefi_model.evaluation.patterns.records import Event, Rules, VolumeShift

RULE = Rules(volume_shift=VolumeShift(reference_bars=8))


@pytest.mark.parametrize("asset", ["equity", "fx", "rate", "commodity"])
def test_volume_shift_matches_scripted_episodes_and_ignores_single_spike(
    asset: Literal["equity", "fx", "commodity", "rate"],
) -> None:
    instrument = market(asset)
    rows, labels = sustained_volume(instrument)
    found = detect(instrument, RULE, rows)
    assert found.volume_eligible == 44
    assert found.volume_abstained == {"warmup": 10}
    scores = score_events(instrument, found.events, labels, families=frozenset({"volume_regime_shift"}),
                          evaluated_bars=found.rows, eligible_bars=found.volume_eligible, tolerance_bars=0)  # fmt: skip
    assert (scores["true_positives"], scores["false_positives"], scores["false_negatives"]) == (2, 0, 0)
    high, low = [event for event in found.events if event.kind == "volume_regime_shift"]
    assert (high.anchor_slot, high.published_slot, low.anchor_slot, low.published_slot) == (22, 24, 39, 41)
    assert high.detector == "market-patterns.v2"
    assert high.confirmation_delay_bars == 2
    assert high.confidence_basis == "delayed_confirmation"
    assert high.level is None
    assert all(cells.fields == ("volume",) for cells in high.evidence)
    assert {cells.slot for cells in high.evidence} == set(range(14, 25))
    assert Event.model_validate_json(high.model_dump_json()) == high
    assert "volume_shift" not in Rules().to_wire()


def test_future_append_or_scale_cannot_rewrite_the_confirmed_prefix() -> None:
    instrument = market()
    source, _ = sustained_volume(instrument)
    stream = Detector(instrument, RULE)
    early = [event for row in source[:25] for event in stream.push(row)]
    changed = (*source[:25], *(row.model_copy(update={"volume": 9_000}) for row in source[25:]))
    result = detect(instrument, RULE, changed)
    assert early == [e for e in result.events if e.published_slot < 25]
    scaled = detect(instrument, RULE, (row.model_copy(update={"volume": (row.volume or 0) * 19}) for row in source))
    assert [(e.direction, e.published_slot) for e in scaled.events if e.kind == "volume_regime_shift"] == [
        ("up", 24),
        ("down", 41),
    ]


@pytest.mark.parametrize("interruption", ["null", "zero", "roll", "unsupplied"])
def test_missing_or_unusable_volume_cannot_complete_a_confirmation(interruption: str) -> None:
    instrument = market()
    source, _ = sustained_volume(instrument)
    rows = source[:25]
    barrier = rows[23]
    if interruption == "roll":
        barrier = barrier.model_copy(update={"state": "roll"})
    elif interruption != "unsupplied":
        barrier = barrier.model_copy(update={"volume": None if interruption == "null" else 0})
    interrupted = (*rows[:23], *((barrier,) if interruption != "unsupplied" else ()), *rows[24:])
    assert not any(e.kind == "volume_regime_shift" for e in detect(instrument, RULE, interrupted).events)
