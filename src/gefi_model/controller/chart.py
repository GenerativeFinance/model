"""Join chart documents to independently resolved identity, rights, and receipt evidence."""

from __future__ import annotations

from dataclasses import dataclass

from gefi_model.canonical import digest
from gefi_model.contracts.chart import ChartEvidence, ChartQuestion, ChartScope, ChartSeries, ChartView, number
from gefi_model.contracts.chart_explanation import (
    AlternativeInterpretation,
    Answered,
    ChartExplanation,
    Claim,
    DeterministicCalculation,
    FinancialInterpretation,
    ObservedFact,
    ProbabilisticEstimate,
    ScenarioOutcome,
)
from gefi_model.contracts.common import parse_timestamp
from gefi_model.controller.specialist_run import SpecialistRun, SpecialistTask
from gefi_model.errors import ContractError


@dataclass(frozen=True)
class VerifiedChart:
    """Inputs from the caller's trusted boundary, resolved for the current request and authorization.

    Constructing this from a candidate answer is not verification. The caller must resolve register identity,
    dataset/source rights, view and evidence content, authority revision, and each eligible receipt.
    """

    scope: ChartScope
    view_digest: str
    evidence_digest: str
    calculations: frozenset[str] = frozenset()
    forecast_reviews: frozenset[str] = frozenset()


def verify_specialist_origin(view: ChartView, task: SpecialistTask, run: SpecialistRun) -> None:
    """Check the existing CLI's task and run linkage. Resolve dataset/authority separately."""
    scope = view.scope
    if (
        view.origin.kind != "specialist_run"
        or view.origin.id != run.run_key
        or view.origin.digest != run.digest()
        or run.run_key != task.run_key
        or run.task_digest != task.digest()
        or run.outcome == "refused"
    ):
        raise ContractError("chart_run_mismatch", "chart origin does not name this delivered specialist run")
    if (
        run.scope != task.scope
        or scope.product_sha != run.product_sha
        or task.product_sha != run.product_sha
        or scope.integration != run.integration
        or (scope.tenant, scope.principal, scope.purpose, scope.as_of, scope.model.id, scope.model.version)
        != (
            run.scope.tenant,
            run.scope.principal,
            run.scope.purpose,
            run.scope.as_of,
            run.scope.model_id,
            run.scope.model_version,
        )
    ):
        raise ContractError("chart_scope_mismatch", "chart scope differs from the specialist run")


def calculation_subject(question: ChartQuestion, evidence_digest: str, claim: DeterministicCalculation) -> str:
    """Record this digest only after verifying the named receipt against the request and its result."""
    return digest({"question": question.digest(), "evidence": evidence_digest, "calculation": claim.to_wire()})


def forecast_subject(question: ChartQuestion, evidence_digest: str, claim: ProbabilisticEstimate) -> str:
    """Review the exact claim (including coverage, inputs, and horizon) bound to the exact question."""
    body = claim.to_wire()
    del body["review"]
    return digest({"question": question.digest(), "evidence": evidence_digest, "estimate": body})


def verify_response(question: ChartQuestion, explanation: ChartExplanation) -> None:
    """Bind the response even when a refusal has no accessible chart, source or receipt."""
    if explanation.scope != question.scope or explanation.question_digest != question.digest():
        raise ContractError("chart_scope_mismatch", "response does not match the chart question")


def verify_chart(
    question: ChartQuestion,
    view: ChartView,
    evidence: ChartEvidence,
    explanation: ChartExplanation,
    *,
    verified: VerifiedChart,
    now: str,
) -> None:
    """Validate joined documents without calling tools, opening data, or granting authority."""
    verify_response(question, explanation)
    if not (question.scope == view.scope == evidence.scope == verified.scope):
        raise ContractError("chart_scope_mismatch", "chart scope differs from independently resolved scope")
    view_digest = view.digest()
    if (
        question.view.id != view.view_id
        or not question.view.digest == view_digest == evidence.view_digest == verified.view_digest
        or evidence.digest() != verified.evidence_digest
    ):
        raise ContractError("chart_identity_mismatch", "view or evidence digest does not match")
    try:
        # strptime also accepts some noncanonical strings. Lexical comparisons below require the exact wire form.
        when = parse_timestamp(now)
        if when.isoformat(timespec="seconds").replace("+00:00", "Z") != now or now < question.scope.as_of:
            raise ValueError
    except ValueError:
        raise ContractError("chart_time_invalid", "verification time must be canonical and at least as-of") from None

    series = {item.id: (index, item) for index, item in enumerate(view.series)}
    locations = _locations(view, evidence, series)
    if not isinstance(explanation.outcome, Answered):
        return
    if not (view.row_range.start <= question.rows.start < question.rows.stop <= view.row_range.stop):
        raise ContractError("chart_selection_invalid", "selected range is outside the view")
    visible = {key for key, (_, item) in series.items() if item.visible}
    selected = set(question.series)
    if not selected or not selected <= visible:
        raise ContractError("chart_selection_invalid", "series selection is empty, unknown or hidden")
    if question.intent == "other":
        raise ContractError("chart_intent_unsupported", "this intent has no supported answer")
    if any(series[key][1].unit is None for key in selected):
        raise ContractError("chart_units_missing", "a selected series has no verified unit")

    claims = explanation.outcome.claims
    by_id = {claim.id: claim for claim in claims}
    if len(claims) != len(by_id):
        raise ContractError("chart_claim_duplicate", "claims must have unique IDs")
    for claim in claims:
        inputs: list[tuple[str, ChartSeries]] = []
        used: set[tuple[int, str]] = set()
        for citation in claim.support:
            cell = citation.cell
            if (
                cell.series not in selected
                or not question.rows.start <= cell.row < question.rows.stop
                or cell.key() in used
                or cell.key() not in locations.get(citation.evidence_id, ())
            ):
                raise ContractError("chart_citation_invalid", "citation is duplicate, unselected, or unverified")
            used.add(cell.key())
            idx, item = series[cell.series]
            row = view.rows[cell.row - view.row_range.start]
            value = row.values[idx]
            if value is None:
                raise ContractError("chart_missing_observation", "a missing observation is not a value")
            if (
                view.axis.kind == "date"
                and row.axis > question.scope.as_of[:10]
                and item.role not in {"scenario", "forecast"}
            ):
                raise ContractError("chart_future_observation", "observed input is later than as-of")
            inputs.append((value, item))
        _check_claim(question, claim, inputs, verified, now)
        if isinstance(claim, AlternativeInterpretation) and not isinstance(
            by_id.get(claim.alternative_to), FinancialInterpretation
        ):
            raise ContractError("chart_alternative_invalid", "alternative must refer to a chart interpretation")


def _locations(
    view: ChartView,
    evidence: ChartEvidence,
    series: dict[str, tuple[int, ChartSeries]],
) -> dict[str, set[tuple[int, str]]]:
    sources = {source.id: source for source in view.sources}
    locations: dict[str, set[tuple[int, str]]] = {}
    for entry in evidence.records:
        if sources.get(entry.source.id) != entry.source:
            raise ContractError("chart_source_mismatch", "evidence names a different source revision")
        if entry.known_at > view.scope.as_of:
            raise ContractError("chart_future_evidence", "source was not known at the chart cutoff")
        keys = {cell.key() for cell in entry.cells}
        if len(keys) != len(entry.cells) or any(
            name not in series or not view.row_range.start <= row < view.row_range.stop for row, name in keys
        ):
            raise ContractError("chart_evidence_invalid", "source has duplicate or out-of-view cells")
        locations[entry.id] = keys
    return locations


def _check_claim(
    question: ChartQuestion,
    claim: Claim,
    inputs: list[tuple[str, ChartSeries]],
    verified: VerifiedChart,
    now: str,
) -> None:
    # Ordinary factual and interpretive claims cannot cite projected values as observations.
    if not isinstance(claim, (ScenarioOutcome, ProbabilisticEstimate)) and any(
        item.role in {"scenario", "forecast"} for _, item in inputs
    ):
        raise ContractError("chart_claim_kind_mismatch", "projected values require a distinct claim kind")
    unit = (
        claim.unit if isinstance(claim, (FinancialInterpretation, AlternativeInterpretation)) else claim.quantity.unit
    )
    common = inputs[0][1].unit
    ratios = isinstance(claim, DeterministicCalculation) and claim.operation == "ratio"
    if any(item.unit != common for _, item in inputs) or (unit.code != "ratio" if ratios else common != unit):
        raise ContractError("chart_units_mismatch", "claim units differ from its evidence")

    if isinstance(claim, ObservedFact):
        if len(inputs) != 1 or inputs[0][0] != claim.quantity.value:
            raise ContractError("chart_observation_changed", "observed text must exactly match one recorded cell")
    elif isinstance(claim, DeterministicCalculation):
        _calculation(question, claim, inputs, verified)
    elif isinstance(claim, ScenarioOutcome):
        if (
            question.intent != "scenario"
            or len(inputs) != 1
            or inputs[0][1].scenario != claim.scenario
            or inputs[0][0] != claim.quantity.value
        ):
            raise ContractError("chart_scenario_mismatch", "hypothetical quantity must name its exact scenario cell")
    elif isinstance(claim, ProbabilisticEstimate):
        _forecast(question, claim, verified, now)


def _calculation(
    question: ChartQuestion,
    claim: DeterministicCalculation,
    inputs: list[tuple[str, ChartSeries]],
    verified: VerifiedChart,
) -> None:
    values = [number(value) for value, _ in inputs]
    if claim.operation == "ratio" and not values[1]:
        raise ContractError("chart_division_by_zero", "ratio has a zero denominator")
    if claim.operation == "sum":
        result = sum(values)
    elif claim.operation == "difference":
        result = values[0] - values[1]
    else:
        result = values[0] / values[1]
    if result != number(claim.quantity.value):
        raise ContractError("chart_calculation_changed", "result does not match the exact operands")
    if calculation_subject(question, verified.evidence_digest, claim) not in verified.calculations:
        raise ContractError("chart_calculation_unverified", "calculation needs a verified receipt for these operands")


def _forecast(question: ChartQuestion, claim: ProbabilisticEstimate, verified: VerifiedChart, now: str) -> None:
    if (
        question.intent != "forecast"
        or claim.target_date <= question.scope.as_of[:10]
        or not 0 < number(claim.coverage) < 1
        or not number(claim.lower) <= number(claim.quantity.value) <= number(claim.upper)
    ):
        raise ContractError("chart_forecast_invalid", "forecast horizon, interval or coverage is invalid")
    review = claim.review
    if (
        review.subject_digest != forecast_subject(question, verified.evidence_digest, claim)
        or not question.scope.as_of <= review.reviewed_at <= now < review.expires_at
        or digest(review.to_wire()) not in verified.forecast_reviews
    ):
        raise ContractError("chart_forecast_unreviewed", "forecast needs a current independent review of this estimate")
