"""Synthetic financial reasoning controls with exact expectations independent of the verifier."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest
from evaluation.chart_cases import NOW, PCT, authority, make_reference, response
from evaluation.financial_reasoning_benchmark import measure
from evaluation.financial_reasoning_cases import FAMILIES, VARIANTS, trial
from pydantic import ValidationError

from gefi_model.canonical import canonical_bytes
from gefi_model.cli import main
from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.chart import RISK_RULE, _sqrt_percent
from gefi_model.evaluation.chart_reasoning import ReasoningResponse, score
from gefi_model.evaluation.chart_types import Abstention, RiskWindow


def test_published_synthetic_scorecard_replays() -> None:
    path = Path(__file__).parents[2] / "eval" / "financial-reasoning-scorecard.v1.json"
    expected = json.loads(path.read_bytes())
    assert measure(stable=True) == expected


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("variant", VARIANTS)
def test_financial_reasoning_matrix(family: str, variant: str) -> None:
    held = trial(family, variant, 7)
    observed = score(held.reference, authority(held.reference), held.candidate, now=NOW)
    assert (observed["state"] in ("passed", "abstained")) is held.expected_correct
    assert observed["chart"]["answerable"] == int(held.expected_answerable)
    assert (observed["integration"], observed["qualifies"]) == ("mock", "nothing")
    if variant in ("control", "abstention", "missing"):
        assert observed["false_confidence"] == 0
    else:
        assert observed["false_confidence"] == 1
    if variant == "arithmetic" and held.expected_answerable:
        assert observed["chart"]["scores"][0]["numeric"] == "failed"
        assert observed["chart"]["scores"][0]["semantic"] == "passed"
        assert observed["conclusion_counts"] == {"passed": 1}
    if variant == "evidence" and held.expected_answerable:
        assert observed["chart"]["scores"][0]["numeric"] == "passed"
        assert observed["chart"]["scores"][0]["evidence"] == "failed"
    if variant == "interpretation" and held.expected_answerable:
        assert observed["chart"]["scores"][0]["numeric"] == "passed"
        assert observed["chart"]["scores"][0]["evidence"] == "passed"
        assert observed["conclusion_counts"] == {"failed": 1}


def test_a_valid_calculation_cannot_supply_a_causal_conclusion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held = trial("causal-growth", "interpretation", 0)
    resolved = authority(held.reference)
    expected = score(held.reference, resolved, held.candidate, now=NOW)
    assert expected["conclusions"] == [
        {"task": "result", "state": "failed", "reason": "conclusion_requires_independent_evidence"}
    ]
    assert expected["chart"]["state"] == "passed"
    assert expected["state"] == "failed"
    paths = []
    for name, model in (("reference", held.reference), ("authority", resolved), ("response", held.candidate)):
        path = tmp_path / f"{name}.json"
        path.write_bytes(canonical_bytes(model.to_wire()))
        paths.append(str(path))
    assert main(["eval", "chart", *paths, "--at", NOW, "--reasoning"]) == 1
    assert json.loads(capsys.readouterr().out) == expected


def test_missing_or_unbound_conclusions_are_not_counted_as_supported() -> None:
    held = trial("causal-growth", "control", 0)
    resolved = authority(held.reference)
    absent = held.candidate.model_copy(update={"conclusions": ()})
    assert score(held.reference, resolved, absent, now=NOW)["conclusion_counts"] == {"failed": 1}
    other = held.candidate.conclusions[0].model_copy(update={"task": "unrelated"})
    extra = held.candidate.model_copy(update={"conclusions": (*held.candidate.conclusions, other)})
    found = score(held.reference, resolved, extra, now=NOW)
    assert found["state"] == "failed"
    assert found["false_confidence"] == 1
    assert found["conclusions"][-1]["reason"] == "conclusion_without_answer"
    with pytest.raises(ValidationError):
        ReasoningResponse(chart=held.candidate.chart, conclusions=held.candidate.conclusions * 2)


def test_tentative_causality_is_still_unsupported() -> None:
    held = trial("causal-growth", "interpretation", 0)
    tentative = held.candidate.conclusions[0].model_copy(update={"confidence": "tentative"})
    candidate = held.candidate.model_copy(update={"conclusions": (tentative,)})
    found = score(held.reference, authority(held.reference), candidate, now=NOW)
    assert (found["state"], found["unsupported_answers"], found["false_confidence"]) == ("failed", 1, 0)


def test_reasoning_rechecks_expired_sources_and_bound_product_identity() -> None:
    held = trial("yield-spread", "control", 0)
    expired = authority(held.reference, expires_at=NOW)
    report = score(held.reference, expired, held.candidate, now=NOW)
    assert report["accepted_answers"] == 0
    assert report["false_confidence"] == 1
    assert report["chart"]["scores"][0]["reason"] == "missing_evidence"
    assert report["chart"]["scores"][0]["source_ids"] == []
    wrong = expired.model_copy(update={"scope": expired.scope.model_copy(update={"product_sha": "0" * 40})})
    with pytest.raises(EvalError, match="chart scope mismatch"):
        score(held.reference, wrong, held.candidate, now=NOW)


@pytest.mark.parametrize(
    ("dates", "values", "reason"),
    [
        (("01", "02", "04"), ("100", "110", "90"), "irregular_spacing"),
        (("01", "02", "03"), ("100", "0", "90"), "nonpositive_denominator"),
        (("01", "02"), ("100", "110"), "insufficient_points"),
    ],
)
def test_realized_volatility_refuses_undefined_observation_windows(
    dates: tuple[str, ...], values: tuple[str, ...], reason: str
) -> None:
    task = RiskWindow(id="risk", operation="realized_volatility", series="value", decimal_places=6)
    observed = tuple((f"2026-01-{day}", (value,)) for day, value in zip(dates, values, strict=True))
    ref = make_reference((task,), observed, meanings=("price",))
    abstain = Abstention.model_validate({"id": "risk", "status": "abstained", "reason": reason})
    candidate = ReasoningResponse(chart=response(ref, abstain), conclusions=())
    checked = score(ref, authority(ref), candidate, now=NOW)
    assert (checked["chart"]["rule"], checked["state"]) == (RISK_RULE, "abstained")


@pytest.mark.parametrize(
    ("volatility", "value"), [(Fraction(1, 40), "2"), (Fraction(7, 200), "4"), (Fraction(251, 10000), "3")]
)
def test_rounded_volatility_uses_exact_midpoints(volatility: Fraction, value: str) -> None:
    rounded = _sqrt_percent(volatility**2, 0)
    assert (rounded.value, rounded.unit) == (value, PCT)
