"""The detector publishes only what the current prefix has confirmed."""

from __future__ import annotations

import pytest
from evaluation.pattern_fixtures import false_break, market, pivot_path, prices
from pydantic import ValidationError

from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.patterns.detector import Detector, detect
from gefi_model.evaluation.patterns.recognition import resample, score_events
from gefi_model.evaluation.patterns.records import BarState, Event, Kind, Rules


def test_false_break_known_event_labels_and_no_early_outcome() -> None:
    target = market()
    bars, labels = false_break(target)
    families: frozenset[Kind] = frozenset({"breakout", "false_breakout", "volume_confirmation"})
    report = detect(target, Rules(), bars)
    scores = score_events(
        target,
        report.events,
        labels,
        families=families,
        tolerance_bars=0,
        evaluated_bars=report.rows,
        eligible_bars=report.eligible,
    )
    assert (scores["true_positives"], scores["false_positives"], scores["false_negatives"]) == (3, 0, 0)
    assert (scores["precision"], scores["recall"], scores["delays_bars"]) == ("1", "1", (0, 0, 0))
    early = detect(target, Rules(), bars[:10])
    assert [event.kind for event in early.events if event.kind in families] == ["breakout", "volume_confirmation"]
    broken = next(e for e in report.events if e.kind == "false_breakout")
    assert (broken.anchor_slot, broken.published_slot, broken.confirmation_delay_bars) == (9, 10, 1)
    assert broken.first_observable_at == bars[10].observed_at
    assert {item.slot for item in broken.evidence} == set(range(1, 11))
    assert Event.model_validate_json(broken.model_dump_json()) == broken


@pytest.mark.parametrize("invert", [False, True])
def test_pivots_become_observable_only_after_the_right_bars(invert: bool) -> None:
    target = market()
    bars = tuple(prices(target, pivot_path(invert=invert)))
    expected = "double_bottom" if invert else "double_top"
    assert not any(e.kind == expected for e in detect(target, Rules(), bars[:20]).events)
    (event,) = [e for e in detect(target, Rules(), bars[:21]).events if e.kind == expected]
    assert (event.anchor_slot, event.published_slot, event.confirmation_delay_bars) == (18, 20, 2)
    assert event.first_observable_at == target.close_time(20)
    assert {cell.slot for cell in event.evidence}.issuperset({10, 14, 18, 20})


def test_price_volume_and_volatility_rules_have_distinct_evidence() -> None:
    target = market()
    bars = tuple(
        prices(target, [10_000] * 9 + [10_300, 10_650, 11_000, 11_350, 11_700, 12_050, 11_600, 11_200, 12_050])
    )
    result = detect(target, Rules(), bars)
    by_kind = {item.kind: item for item in result.events}
    assert set(by_kind).issuperset(
        {
            "range",
            "trend",
            "breakout",
            "confirmed_breakout",
            "drawdown",
            "recovery",
            "price_gap",
            "volatility_cluster",
            "reversal_candidate",
        }
    )
    recovery = by_kind["recovery"]
    assert {cell.slot for cell in recovery.evidence}.issuperset({14, 15, 17})
    assert "volume_confirmation" not in by_kind


@pytest.mark.parametrize("problem", ["missing", "halt", "illiquid", "split", "roll", "zero_volume", "late", "not_sent"])
def test_discontinuities_do_not_forge_confirmations(problem: BarState | str) -> None:
    target = market()
    bars, _ = false_break(target)
    later = bars[10]
    if problem == "zero_volume":
        later = later.model_copy(update={"volume": 0})
    elif problem == "late":
        later = later.model_copy(update={"observed_at": target.close_time(11)})
    elif problem != "not_sent":
        later = later.model_copy(update={"state": problem})
    path = (*bars[:10], later, *bars[11:]) if problem != "not_sent" else (*bars[:10], *bars[11:])
    receipt = detect(target, Rules(), path)
    assert receipt.abstained["unsupplied_slots" if problem == "not_sent" else problem] == 1
    assert not any(
        e.kind in {"confirmed_breakout", "false_breakout", "price_gap"} and e.published_slot > 9 for e in receipt.events
    )


def test_quote_arrival_mutation_rescaling_and_chart_basis() -> None:
    target = market("rate")
    bars = tuple(prices(target, pivot_path()))
    altered = (*bars[:21], *prices(target, [70_000, 75_000], offset=21))
    clean = detect(target, Rules(), bars)
    changed = detect(target, Rules(), altered)
    limit = target.close_time(20)
    assert tuple(e for e in clean.events if e.first_observable_at <= limit) == tuple(
        e for e in changed.events if e.first_observable_at <= limit
    )
    scaled = detect(target, Rules(), prices(target, pivot_path(), scale=17))
    assert [(e.kind, e.direction, e.published_slot) for e in clean.events] == [
        (e.kind, e.direction, e.published_slot) for e in scaled.events
    ]
    with pytest.raises(EvalError, match="pattern_market_unit_mismatch"):
        detect(target, Rules(), [bars[0].model_copy(update={"unit": "yield_bps"})])
    with pytest.raises(EvalError, match="pattern_price_basis_unsupported"):
        Detector(target.model_copy(update={"price_basis": "trade_result"}), Rules())
    with pytest.raises(EvalError, match="pattern_observation_before_close"):
        detect(target, Rules(), [bars[0].model_copy(update={"observed_at": target.close_time(0) - 1})])
    with pytest.raises(EvalError, match="pattern_bars_out_of_order"):
        detect(target, Rules(), [bars[0], bars[0]])
    with pytest.raises(ValidationError, match=r"type=bool|integer"):
        type(bars[0]).model_validate({**bars[0].to_wire(), "close": True})


def test_resampling_needs_complete_available_constituents() -> None:
    target = market()
    bars, _ = false_break(target)
    slower, rolled = resample(target, bars, 3)
    rows = tuple(rolled)
    assert [item.bar.observed_at for item in rows] == [target.close_time(n) for n in (2, 5, 8, 11, 14)]
    assert rows[3].constituent_sha256 == tuple(bar.identity() for bar in bars[9:12])
    assert rows[3].bar.close == bars[11].close
    assert not any(
        item.kind == "false_breakout" for item in detect(slower, Rules(lookback=3), (r.bar for r in rows)).events
    )
    _, missing = resample(target, (*bars[:10], *bars[11:]), 3)
    assert [item.bar.slot for item in missing] == [0, 1, 2, 4]


def test_forecast_evidence_cannot_be_backdated_into_a_pattern_event() -> None:
    target = market()
    bars, _ = false_break(target)
    result = detect(target, Rules(), bars)
    event = next(e for e in result.events if e.kind == "false_breakout")
    backdated = event.model_copy(update={"first_observable_at": target.close_time(event.anchor_slot)})
    with pytest.raises(ValidationError, match="pattern evidence must precede issue time"):
        Event.model_validate_json(backdated.model_dump_json())


def test_quiet_and_bounded_noise_are_hard_negatives() -> None:
    target = market("fx")
    sequence = [10_000] * 40 + [10_000 + (i * 13 + 19) % 17 - 8 for i in range(120)]
    result = detect(target, Rules(), prices(target, sequence))
    assert {event.kind for event in result.events} == {"range"}
    assert result.eligible == 152


def test_outside_bar_cannot_confirm_both_pivot_extremes() -> None:
    target = market()
    bars = list(prices(target, pivot_path()))
    bars[18] = bars[18].model_copy(update={"low": 9900})
    result = detect(target, Rules(), bars)
    assert not any(e.kind in {"double_top", "double_bottom"} and e.anchor_slot == 18 for e in result.events)
