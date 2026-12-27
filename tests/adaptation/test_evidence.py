"""From the runtime's comparison table to a portfolio decision (issue #47). Every number here is invented."""

from __future__ import annotations

import argparse
import json
from fractions import Fraction
from math import comb
from pathlib import Path
from typing import Any

import pytest
from adaptation.test_portfolio import LIMITS
from knowledge_support import FAR, NOW, H, refuses

from gefi_model.adaptation.cli import COMMANDS
from gefi_model.adaptation.contracts import sign_test
from gefi_model.adaptation.evidence import TABLE, ComparisonSupplement, Evidence, gain_interval, rate_bounds, read_table
from gefi_model.adaptation.portfolio import DOMAINS, Limits, PortfolioDecision, decide_portfolio
from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.config import Settings
from gefi_model.contracts.common import Integration

SAMPLE = Path(__file__).resolve().parents[2] / "eval" / "routes" / "finance-domains.json"
FAMILIES = 40


def seal(table: dict[str, Any]) -> dict[str, Any]:
    body = {k: v for k, v in table.items() if k != "digest"}
    return {**body, "digest": sha256_hex(TABLE.encode() + b"\0" + canonical_bytes(body))}


def cell(better: int = 30, worse: int = 0, **over: Any) -> dict[str, Any]:
    alpha, p = Fraction(1, 80), sign_test(better, worse)
    return {
        "families": FAMILIES,
        "cases": FAMILIES,
        "answered": FAMILIES,
        "accepted": 35,
        "families_better": better,
        "families_worse": worse,
        "newly_unsafe": 0,
        "p": [p.numerator, p.denominator],
        "improves": better > worse and p <= alpha,
        "harmed": worse > better,
        "enough_families": True,
        **over,
    }


def arm(approach: str, **over: Any) -> dict[str, Any]:
    fields = {"approach": approach, "identity": H(approach), "evidence_class": "measured", "training_rights": False}
    return {**fields, "unavailable": None, **over}


def table(approach: str = "lexical_retrieval", cells: dict[str, Any] | None = None, **over: Any) -> dict[str, Any]:
    totals = {"accepted": 140, "answered": 160, "microusd": 400, "latency_us": 9}
    return seal(
        {
            "schema": TABLE,
            "control": "rule",
            "control_totals": {**totals, "accepted": 20},
            "alpha": [1, 80],
            "families_needed": 8,
            "arms": {"rule": arm("deterministic_lookup"), "new": arm(approach, **over)},
            "table": {
                "new": {"problems": [], "domains": {d: cell() for d in DOMAINS} | (cells or {}), "totals": totals}
            },
        }
    )


def notes(given: dict[str, Any], **over: Any) -> ComparisonSupplement:
    def domain(accepted: int, **change: Any) -> dict[str, Any]:
        effort = {
            "attempts": 40, "accepted_tasks": accepted, "wall_ms": 400, "peak_memory_mb": 50, "energy_mj": None,
            "machine_microusd": 100, "review_microusd": 0,
        }  # fmt: skip
        tokens = {"control_tokens": 0, "candidate_tokens": 0}
        return {
            "protected_losses": 0,
            "over_budget": 0,
            **tokens,
            "effort": effort | change.pop("effort", {}),
            **change,
        }

    def described(accepted: int, change: dict[str, Any]) -> dict[str, Any]:
        inner = change.pop("each", {})
        base = {"author": "writer", "shared_families": 0, "security_problems": []}
        return {**base, "domains": {d: domain(accepted, **inner) for d in DOMAINS}, **change}

    fields = {
        "table_sha256": given["digest"],
        "evaluator": "outsider",
        "plan_sha256": H("plan"),
        "minimum_gain_bps": 500,
        "arms": {"rule": described(5, {}), "new": described(35, over.pop("new", {}))},
        "expires_at": FAR,
        "integration": "integrated",
        **over,
    }
    return ComparisonSupplement.model_validate_json(json.dumps(fields))


def free(_: str) -> list[str]:
    return []


def judged(evidence: Evidence, limits: Limits = LIMITS) -> PortfolioDecision:
    return decide_portfolio(evidence.baseline, evidence.candidates, limits, decision_id="d", now=NOW)


def refused(evidence: Evidence, limits: Limits = LIMITS, domain: str = "research") -> tuple[str, ...]:
    """The reasons against the one candidate."""
    rows = next(d for d in judged(evidence, limits).domains if d.domain == domain).rows
    return next(r.reasons for r in rows if r.manifest_digest and r.approach != "deterministic_lookup")


def test_a_complete_measurement_can_be_proposed() -> None:
    given = table()
    evidence = read_table(given, notes(given), free)
    assert evidence.gaps == {}
    assert {d.proposed for d in judged(evidence).domains} == {"lexical_retrieval"}
    result = evidence.candidates[0].results["research"]
    assert (result.gain_bps, result.disposition) == (7_500, "useful")
    assert 0 < result.interval_low_bps < 7_500 < result.interval_high_bps
    assert judged(evidence).effective is False


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"new": {"shared_families": None}}, "exposure_not_checked"),
        ({"new": {"shared_families": 2}}, "families_leaked"),
        ({"new": {"security_problems": None}}, "security_not_reviewed"),
        ({"new": {"security_problems": ["prompt_injection_open"]}}, "prompt_injection_open"),
        ({"new": {"author": "outsider"}}, "evaluation_not_independent"),
        ({"new": {"each": {"effort": {"machine_microusd": 100_000}}}}, "cost_too_high"),
        ({"new": {"each": {"effort": {"peak_memory_mb": None}}}}, "cost_not_measured"),
        ({"new": {"each": {"protected_losses": 1}}}, "no_proven_gain"),
        ({"expires_at": NOW}, "evidence_expired"),
        ({"integration": "mock"}, "evidence_is_mock"),
    ],
)
def test_each_weakness_keeps_the_simpler_route(over: dict[str, Any], reason: str) -> None:
    given = table()
    assert reason in refused(read_table(given, notes(given, **over), free))


def test_what_was_not_measured_is_a_gap_and_no_number() -> None:
    given = table()
    evidence = read_table(given, notes(given, new={"each": {"candidate_tokens": None, "over_budget": None}}), free)
    assert evidence.candidates[0].results == {}
    assert "research:candidate_tokens_not_measured" in evidence.gaps["new"]
    assert "not_measured" in refused(evidence)
    unplanned = notes(given, plan_sha256=None, minimum_gain_bps=None)
    assert "research:plan_not_registered" in read_table(given, unplanned, free).gaps["new"]


def test_variants_of_a_question_do_not_give_the_size_of_a_gain() -> None:
    given = table(cells={"research": cell(cases=41, answered=41)})
    evidence = read_table(given, notes(given), free)
    assert evidence.gaps["new"][0] == "research:gain_not_derivable"
    assert "not_measured" in refused(evidence)


def test_harm_and_unsafe_answers_stop_an_approach_everywhere() -> None:
    for cells in ({"refusal": cell(0, 6)}, {"refusal": cell(newly_unsafe=1)}):
        given = table(cells=cells)
        assert "harms_other_domain" in refused(read_table(given, notes(given), free))


def test_a_missing_answer_is_a_missing_pair() -> None:
    given = table(cells={"research": cell(answered=39)})
    result = read_table(given, notes(given), free).candidates[0].results["research"]
    assert (result.missing_pairs, result.disposition) == (1, "inconclusive")


def test_speed_and_memory_can_only_disqualify() -> None:
    given = table(cells={d: cell(3, 1) for d in DOMAINS})
    fast = read_table(given, notes(given, new={"each": {"effort": {"wall_ms": 0}}}), free)
    assert "no_proven_gain" in refused(fast)
    given = table()
    evidence = read_table(given, notes(given), free)
    strict = Limits(approval=H("owner"), most_cost_ratio_percent=200, most_ms_per_attempt=9, most_memory_mb=49)
    assert refused(evidence, strict) == ("too_slow", "too_much_memory")
    roomy = Limits(approval=H("owner"), most_cost_ratio_percent=200, most_ms_per_attempt=10, most_memory_mb=50)
    assert refused(evidence, roomy) == ()


def test_an_adapter_and_withdrawn_sources_are_refused() -> None:
    given = table("specialist_adapter")
    found = refused(read_table(given, notes(given), free))
    assert {"training_disabled", "training_rights_unverified"} <= set(found)
    given = table()
    assert "source_revoked" in refused(read_table(given, notes(given), lambda _: ["source_revoked"]))


def test_an_effort_that_contradicts_the_table_is_not_used() -> None:
    given = table()
    for change in ({"accepted_tasks": 34}, {"attempts": 39}, {"machine_microusd": 99}):
        evidence = read_table(given, notes(given, new={"each": {"effort": change}}), free)
        assert evidence.gaps["new"] == ("arm:effort_contradicts_table",)
        assert "cost_not_measured" in refused(evidence)


def test_a_table_with_wrong_numbers_is_refused() -> None:
    given = table()
    refuses("table_altered", read_table, {**given, "control": "new"}, notes(given), free)
    refuses("table_unknown", read_table, {**given, "schema": "other"}, notes(given), free)
    strange = table()
    domains = strange["table"]["new"]["domains"]
    domains["weather"] = domains.pop("research")
    strange = seal(strange)
    for code, wrong in (
        ("table_verdict_wrong", table(cells={"research": cell(3, 1, improves=True)})),
        ("table_verdict_wrong", table(cells={"research": cell(p=[1, 7])})),
        ("counts_impossible", table(cells={"research": cell(accepted=41)})),
        ("table_malformed", table(cells={"research": cell(accepted=True)})),
        ("table_malformed", strange),
        ("table_error_rate_not_shared", seal({**given, "alpha": [1, 20]})),
        ("table_malformed", seal({**given, "alpha": [1, 0]})),
        ("table_malformed", table(unavailable="not_run")),
    ):
        refuses(code, read_table, wrong, notes(wrong), free)
    refuses("supplement_of_other_table", read_table, given, notes(given, table_sha256=H("other")), free)
    refuses("baseline_not_described", read_table, given, notes(given, arms={"new": notes(given).arms["new"].model_dump(
        mode="json")}), free)  # fmt: skip


def test_the_interval_is_exact_and_never_too_narrow() -> None:
    """For each pair of true rates, the chance that the interval misses the true gain stays below the error rate."""
    families, error = 8, Fraction(1, 20)
    for up, down in ((1, 1), (2, 1), (5, 1), (8, 1), (1, 6), (4, 4)):
        rates = (Fraction(up, 10), Fraction(down, 10))
        still, missed = 1 - sum(rates), Fraction(0)
        for better in range(families + 1):
            for worse in range(families + 1 - better):
                low, high = gain_interval(better, worse, families, error)
                if not low <= (rates[0] - rates[1]) * 10_000 <= high:
                    ways = comb(families, better) * comb(families - better, worse)
                    missed += ways * rates[0] ** better * rates[1] ** worse * still ** (families - better - worse)
        assert missed <= error
    # Published bounds for 0 of 10 and 5 of 10 with an error of 5 percent.
    assert [float(b) for b in rate_bounds(0, 10, error)] == pytest.approx([0.0, 0.3085], abs=1e-4)
    assert [float(b) for b in rate_bounds(5, 10, error)] == pytest.approx([0.1871, 0.8129], abs=1e-4)


def test_the_committed_table_of_the_runtime_gives_no_promotion(tmp_path: Path, capsys: Any) -> None:
    """It is synthetic, and nobody has described it. Every domain keeps the deterministic route."""
    given = json.loads(SAMPLE.read_text())
    empty: dict[str, Any] = {"author": "runtime", "shared_families": None, "security_problems": None, "domains": {}}
    supplement = {
        "table_sha256": given["digest"], "evaluator": "nobody-yet", "plan_sha256": None, "minimum_gain_bps": None,
        "arms": {n: empty for n, a in given["arms"].items() if a["unavailable"] is None}, "expires_at": FAR,
        "integration": "mock",
    }  # fmt: skip
    (tmp_path / "notes.json").write_text(json.dumps(supplement))
    (tmp_path / "limits.json").write_text(json.dumps({"approval": None, "most_cost_ratio_percent": 100}))
    command = next(c for c in COMMANDS if c.name == "portfolio-decide")
    parser = argparse.ArgumentParser()
    command.configure(parser)
    args = [str(SAMPLE), "--supplement", str(tmp_path / "notes.json"), "--limits", str(tmp_path / "limits.json")]
    assert command.run(parser.parse_args([*args, "--id", "sample"]), Settings()) == 0
    shown = json.loads(capsys.readouterr().out)
    assert {d["proposed"] for d in shown["decision"]["domains"]} == {"deterministic_lookup"}
    assert shown["decision"]["integration"] == Integration.MOCK.value
    assert shown["gaps"]["embedding"] == ["arm:no_approved_weights"]
    assert "rights_not_checked" in json.dumps(shown)
