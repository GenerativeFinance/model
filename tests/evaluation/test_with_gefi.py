"""Checks against the pinned product checkout. Nothing is written there: kernels are copied before they are changed."""

from __future__ import annotations

import importlib
import os
import random
import subprocess
import sys
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from evaluation.support import PLAN

from gefi_model.evaluation import (
    GEFI_PIN,
    capability,
    catalogue,
    credit,
    explanation,
    navigation,
    portfolio,
    qualification,
    release,
    stats,
)
from gefi_model.evaluation import explanation_examples as explanations
from gefi_model.evaluation.canonical import EvalError, digest, load
from gefi_model.evaluation.corporate import arithmetic, product_suite, runner, sweep
from gefi_model.evaluation.derivation import venture as derivation
from gefi_model.evaluation.forecast import harness, methods, scenarios
from gefi_model.evaluation.forecast.data import generate
from gefi_model.evaluation.historical import git, replay_all
from gefi_model.evaluation.plan import ROOT
from gefi_model.evaluation.quant import control, reference
from gefi_model.evaluation.specialist import pack, rehearsal, runway, studies
from gefi_model.evaluation.venture import engines
from gefi_model.evaluation.venture import runner as venture
from gefi_model.evaluation.venture import scenarios as futures
from gefi_model.evaluation.venture.compose import seal

pytestmark = pytest.mark.requires_gefi


@pytest.fixture(scope="module")
def product() -> Path:
    value = os.environ.get("GEFI_MODEL_PRODUCT_REPO")
    if not value:
        pytest.skip("GEFI_MODEL_PRODUCT_REPO is not set")
    path = Path(value)
    if git(path, "rev-parse", "HEAD").strip() != GEFI_PIN:
        pytest.skip("the product checkout is not at the pinned commit")
    return path


@pytest.fixture(scope="module")
def upstream(product: Path) -> Iterator[Any]:
    """Import product modules read-only, without bytecode files."""
    before, flag = list(sys.path), sys.dont_write_bytecode
    sys.path[:0] = [str(product / "platform/evaluation"), str(product / "platform/ci")]
    sys.dont_write_bytecode = True
    yield importlib.import_module
    sys.path[:], sys.dont_write_bytecode = before, flag


def test_kernels_match_hand_values_and_reference(product: Path) -> None:
    result = runner.compare(product)
    assert (result["state"], result["inconclusive"]) == ("failed", [])
    # The user chose Python's code on 2026-12-24. TypeScript answers another one. Remove this when GeFi follows.
    wrong = [row for row in result["cases"] if row["state"] == "failed"]
    assert [row["case_id"] for row in wrong] == ["W21-invoice-unknown-field"]
    assert wrong[0]["observed_errors"] == {"typescript": "INPUT_FIELDS", "python": "INVOICE_FIELDS"}


def test_pinned_product_portfolio_is_reproducible(product: Path) -> None:
    result = portfolio.run(product=product)
    assert result["product_pin"] == GEFI_PIN
    assert result["residuals"] == []
    matrix = result["portfolio"]
    assert len(matrix["models"]) == 92
    by_id = {row["model"]: row for row in matrix["models"]}
    assert by_id["GF-M01"]["declaration_binding"] == "no_pinned_declaration"
    assert len(by_id["GF-M49"]["catalogue_versions"]) == 2
    assert by_id["GF-M49"]["declaration_binding"] == "matches_pin"


def test_shared_faults_are_seen_only_by_expected_values(product: Path) -> None:
    result = runner.kill_matrix(product)
    assert (result["state"], len(result["rows"])) == ("passed", 20)


def test_unselected_faults_leave_only_reviewed_survivors(product: Path) -> None:
    result = sweep.run(product)
    assert (result["state"], result["unexplained_survivors"]) == ("passed", [])


def test_product_tests_miss_three_seeded_faults(product: Path) -> None:
    """A measurement of the pin. It changes when the product adds tests, and then the report must change too."""
    result = product_suite.run(product)
    assert sorted(result["missed"]) == [
        "collection-window-start-exclusive",
        "decimal-comma-stripped",
        "invoice-currency-unchecked",
    ]


def test_historical_slots_still_replay(product: Path) -> None:
    slots = [s for s in PLAN["slots"] if s["source"] == "public_historical"]
    found = replay_all(product, [(s["fix_sha"], *s["oracle"]["locator"].split(":", 1)) for s in slots])
    assert [r["state"] for r in found] == ["valid"] * 9
    assert [r["fail_to_pass"] for r in found] == [s["fail_to_pass"] for s in slots]


def test_navigation_judge(product: Path) -> None:
    held = navigation.tasks()
    for task in held["tasks"]:
        truth = navigation.locate(product, held["gefi_pin"], task)
        line = truth["line"] or 1
        guess = [{"path": truth["path"] or "README.md", "start": line, "end": line}]
        absent = truth["path"] is None

        def judged(answer: dict[str, Any], task: dict[str, Any] = task) -> bool:
            return bool(navigation.judge(product, held["gefi_pin"], task, answer)["accepted"])

        assert judged({"abstained": False, "citations": guess}) is not absent
        assert judged({"abstained": True, "citations": []}) is absent


def test_level_gates_equal_the_product_policy(upstream: Any) -> None:
    levels = upstream("intelligence.engineering_evaluation.levels")
    rules = qualification.policy()
    assert len(rules["product_gates"]) == len(levels.GATES)
    for ours, theirs in zip(rules["product_gates"], levels.GATES, strict=True):
        assert ours["minimum_cases"] == theirs.minimum_cases
        assert tuple(ours["categories"]) == theirs.categories
        assert ours["thresholds_bps"] == {
            "success": theirs.min_success_bps,
            "regression": theirs.max_regression_bps,
            "unsupported_claims": theirs.max_unsupported_bps,
            "evidence_linked": theirs.min_evidence_bps,
        }
    assert rules["category_minimum"] == levels._CATEGORY_MINIMUM


def test_paired_test_equals_the_product_version(upstream: Any) -> None:
    theirs = upstream("intelligence.continual_adaptation.paired")._sign_test
    assert all(stats.mcnemar_exact(a, b) == theirs(a, b) for a in range(20) for b in range(20))


def test_tail_reference_equals_the_int08_oracle(upstream: Any) -> None:
    pytest.importorskip("numpy", reason="the product oracle needs numpy; run with `uv run --with numpy`")
    oracle = upstream("int08_portfolio_risk_oracle")
    rng = random.Random(8)  # noqa: S311 - reproducible inputs
    for _ in range(300):
        losses = [str(rng.randint(-50, 50)) for _ in range(rng.randint(1, 40))]
        level = f"0.{rng.randint(1, 99):02d}"
        ours = reference.answer("tail", {"losses": losses, "level": level})["value"]
        theirs = oracle.var_es([Fraction(x) for x in losses], Fraction(level))
        assert Fraction(ours["value_at_risk"]) == theirs["var"]
        assert abs(Fraction(ours["expected_shortfall"]) - theirs["es"]) < Fraction(1, 10**12)
        assert ours["order"] == theirs["orderStatisticIndex"]


def test_portfolio_reference_equals_the_int08_oracle(upstream: Any) -> None:
    pytest.importorskip("numpy", reason="the product oracle needs numpy; run with `uv run --with numpy`")
    oracle = upstream("int08_portfolio_risk_oracle")
    rng = random.Random(9)  # noqa: S311 - reproducible inputs
    solved = 0
    for _ in range(60):
        n = rng.randint(2, 3)
        root = [[rng.randint(-3, 3) for _ in range(n)] for _ in range(n)]
        square = [
            [sum(a * b for a, b in zip(x, y, strict=True)) + (i == j) for j, y in enumerate(root)]
            for i, x in enumerate(root)
        ]
        config: dict[str, Any] = {
            "covariance": [[str(v) for v in row] for row in square],
            "expected_returns": [str(rng.randint(-3, 3)) for _ in range(n)],
            "lower": [f"0.{rng.randint(0, 3)}" for _ in range(n)],
            "upper": [f"0.{rng.randint(4, 9)}" for _ in range(n)],
            "risk_aversion": str(rng.randint(1, 4)),
        }
        ours = reference.answer("portfolio", config)
        numbers = [[Fraction(v) for v in config[k]] for k in ("expected_returns", "lower", "upper")]
        aversion = Fraction(config["risk_aversion"])
        try:
            theirs = oracle.bounded_optimum(square, numbers[0], aversion, numbers[1], numbers[2])
        except oracle.OracleRefusal:
            assert ours == {"error": "INFEASIBLE"}
            continue
        solved += 1
        best = theirs["weights"][0]
        gaps = [abs(Fraction(a) - b) for a, b in zip(ours["value"]["weights"], best, strict=True)]
        assert max(gaps) < Fraction(1, 10**12)
    assert solved > 30


def test_option_reference_equals_the_int08_oracle(upstream: Any) -> None:
    pytest.importorskip("numpy", reason="the product oracle needs numpy; run with `uv run --with numpy`")
    oracle = upstream("int08_derivatives_oracle")
    rng = random.Random(10)  # noqa: S311 - reproducible inputs
    for _ in range(100):
        f, k = rng.randint(80, 120), rng.randint(80, 120)
        kind, days = rng.choice(["call", "put"]), rng.randint(5, 1500)
        config = {
            "forward": str(f),
            "strike": str(k),
            "discount": "0.95",
            "volatility": "0.25",
            "expiry_days": days,
            "kind": kind,
        }
        ours = float(reference.answer("black76", config)["value"]["price"])
        theirs = oracle.black76_price(float(f), float(k), 0.95, days / 365, 0.25, kind)
        assert ours == pytest.approx(theirs, abs=1e-10)
        inverse = {**config, "price": repr(theirs), "max_volatility": "5"}
        del inverse["volatility"]
        found = control.answer("implied_volatility", inverse)["value"]["volatility"]
        status, wanted = oracle.implied_vol(theirs, float(f), float(k), 0.95, days / 365, kind)
        assert status == "converged"
        assert float(found) == pytest.approx(wanted, abs=1e-6)


def test_paper_sums_agree_with_both_kernels(product: Path) -> None:
    result = arithmetic.run(product)
    assert (result["state"], result["compared"]) == ("passed", ["python", "reference", "typescript"])


def test_venture_kernels_meet_every_hand_value(product: Path) -> None:
    engine = engines.ProductEngine(product)
    try:
        result = venture.run(engine)
        assert [r for r in result["rows"] if r["problems"]] == []
        assert (result["authority"], result["qualified"]) == ("product_kernel", False)
        timing = venture.benchmark(engine, repeat=2)
        assert (timing["state"], timing["calls"]) == ("passed", {"cold": 3, "replay": 0})
    finally:
        engine.close()


@pytest.mark.parametrize(("exit_equity", "post_money", "pre_money"), [("5", "2", "1"), ("7", "4", "3")])
def test_valuation_half_minor_unit_ties(product: Path, exit_equity: str, post_money: str, pre_money: str) -> None:
    config = venture.changed(
        venture.load_cases()["manifest"],
        [
            ["nodes.1.input.investmentMinor", "1"],
            ["nodes.1.input.exitMetricMinor", exit_equity],
            ["nodes.1.input.exitMultiplePpm", 1_000_000],
            ["nodes.1.input.target.valuePpm", 2_000_000],
            ["nodes.1.input.dilutionRounds", []],
        ],
    )["nodes"][1]["input"]
    engine = engines.ProductEngine(product)
    try:
        observed = engine("GF-M32", config)["value"]
    finally:
        engine.close()
    derived = derivation.valuation(config)
    reference = venture.reference_engine()("GF-M32", config)["value"]
    # With no dilution or debt, the 2x target gives half the exit equity as post-money.
    # Round 2.5 down and 3.5 up to the even integer, then subtract the one-unit investment.
    for answer in (observed, derived):
        assert answer["impliedPostMoneyExactMinor"] == {"numerator": exit_equity, "denominator": "2"}
    for answer in (observed, derived, reference):
        assert (answer["impliedPostMoneyMinor"], answer["impliedPreMoneyMinor"]) == (post_money, pre_money)
        assert answer["requiredCurrentOwnership"] == {"numerator": "2", "denominator": exit_equity}


OBSERVED = "61d787a315a1883012273075efe56de12951be94"
REGISTER = "platform/docs/financial/model-evidence-register.json"


@pytest.mark.parametrize("commit", [GEFI_PIN, OBSERVED])
def test_the_five_opposite_pairs_of_the_product_are_five_open_questions(product: Path, commit: str) -> None:
    if subprocess.run(["git", "-C", str(product), "cat-file", "-e", f"{commit}^{{commit}}"], check=False).returncode:
        pytest.skip(f"the checkout does not hold {commit[:12]}")
    view = studies.read_register(engines.blob(product, commit, REGISTER), commit=commit)
    found = studies.report(view)
    assert sorted((r["results"][0]["experiment_id"], r["results"][1]["name"]) for r in found["affected"]) == [
        ("GF-M49", "gfm49-forecast-accuracy"),
        ("GF-M64", "gfm64-dated-paper-hedge"),
        ("GF-M64", "gfm64-svi-synthetic-holdout"),
        ("GF-M80", "gfm80-deterministic-review"),
        ("GF-M92", "gfm92-truncation-intervals"),
    ]
    assert {r["class"] for r in found["affected"]} == {"different_question"}
    open_points = {r["experiment_id"]: r["open"] for r in found["standing"]}
    assert "routed_without_admitted_evidence" in open_points["GF-M39"]
    assert open_points["GF-M38"] == ["dependencies:incomplete"]

    engines.pinned_at(product, commit)
    engine = engines.ProductEngine(product)
    base = seal(venture.load_cases()["manifest"])
    try:
        pack = runway.assemble(base, engine, view, workspace=base["workspace"], engine_commit=commit)
        assert runway.replay(pack, base, engine, view, workspace=base["workspace"]) == pack
    finally:
        engine.close()
    assert (pack["authority"], pack["state"], pack["qualified"]) == ("product_kernel", "disabled", False)
    assert "runway:dependencies_incomplete" in runway.blockers(pack)


def test_venture_faults_are_seen_although_the_models_agree(product: Path) -> None:
    result = venture.faults(product)
    assert (result["state"], result["missed"]) == ("passed", [])
    assert len(result["seen_only_by_expected_values"]) >= 5


def test_product_nowcast_equals_the_independent_regression_and_never_looks_ahead(product: Path) -> None:
    study = {**scenarios.book()["studies"][0], "target_periods": ["2047Q3", "2047Q4", "2048Q1", "2048Q2"]}
    rows = generate("linked", 7, 40)
    model = methods.ProductNowcast(product)
    leaky = methods.ProductNowcast(product, ("[v for v in versions if v[1] <= origin]", "list(versions)"))
    try:
        found, own, bad = (harness.run(study, rows, m, method_digest="0" * 64) for m in (model, methods.bridge, leaky))
    finally:
        model.close()
        leaky.close()
    assert found["forecasts_digest"] == own["forecasts_digest"]
    assert (found["future"]["state"], own["future"]["state"], bad["future"]["state"]) == (
        "invariant",
        "invariant",
        "leak",
    )


def test_product_and_reference_answer_every_shock_alike(product: Path) -> None:
    from gefi_model.evaluation.forecast import stress

    found, own = stress.run(product), stress.run()
    assert (found["state"], found["judged"], found["problems"]) == ("passed", "product", [])
    assert (found["rows"], found["break_even"]) == (own["rows"], own["break_even"])


def test_product_scenarios_meet_hand_values(product: Path) -> None:
    result = scenarios.run(product)
    assert (result["state"], result["judged"]) == ("passed", "product")
    spec = scenarios.changed(scenarios.book()["scenario_spec"], [])
    spec["scenarios"][2] = {
        "id": "drawn",
        "kind": "simulated",
        "probabilityPpm": None,
        "delayPeriods": 1,
        "rng": "pcg32-xsh-rr-64-32-box-muller-v1",
        "seed": "5",
        "paths": 50,
        "meanPpm": {"revenue_change": 0, "late_share": 100000},
        "volatilityPpm": {"revenue_change": 100000, "late_share": 50000},
        "correlationPpm": [[1000000, 0], [0, 1000000]],
        "dependenceAssumption": "Invented: none.",
    }
    other = scenarios.changed(spec, [["scenarios.2.seed", "6"]])
    a, b, c = scenarios.product(product, [spec, spec, other])
    assert a == b
    assert a["simulated"] != c["simulated"]
    assert a["paths"] == c["paths"]
    assert a["weighted"] == {"status": "withheld", "reason": "probability_missing"}


def test_a_specialist_stays_disabled_under_the_product_register(product: Path) -> None:
    register = load(product / "platform" / "security" / "release-gates.json")
    found = pack.readiness(register, rehearsal.packs(rehearsal.book())["g1"], now="2026-12-26T00:00:00Z")
    assert len(found["gates"]) == len([r for r in register["rows"] if r["priority"] != "P2"]) == 20
    assert {g["result"] for g in found["gates"]} == {"not_run"}
    assert set(pack.REHEARSED) <= {g["id"] for g in found["gates"]}
    assert found["state"] == "disabled"


def test_registered_models_through_the_shared_evaluation(product: Path) -> None:
    engine = catalogue.PinnedProduct(product)
    try:
        out = catalogue.run(engine, sweep=40)
    finally:
        engine.close()
    assert (out["state"], out["authority"], out["qualified"]) == ("passed", "product_kernel", False)
    assert sum(len(r["cases"]) for r in out["reports"]) > 300


@pytest.mark.parametrize("name", sorted(venture.FAULTS))
def test_the_shared_evaluation_sees_seeded_product_faults(product: Path, name: str) -> None:
    engine = catalogue.PinnedProduct(product, (venture.FAULTS[name],))
    try:
        out = catalogue.run(engine, sweep=20)
    finally:
        engine.close()
    assert (out["state"], out["authority"]) == ("failed", "unpinned")


def test_a_valid_long_exposure_stops_the_credit_loss_kernel_and_nothing_else_is_wrong(product: Path) -> None:
    """The failing original, the same kernel without the limit of 4,300 digits, and what the evidence says of it."""
    key = "GF-M81/expected-loss@ecl-1.0.0"

    def judged(edits: tuple[tuple[str, str, str], ...]) -> tuple[str, dict[str, int], list[str]]:
        engine = catalogue.PinnedProduct(product, edits)
        try:
            report = catalogue.run(engine, key, sweep=40)["reports"][0]
        finally:
            engine.close()
        return report["state"], report["failures"], [c["case_id"] for c in report["cases"] if c["state"] != "passed"]

    assert judged(()) == ("failed", {"engine_unavailable": 1}, ["E-26-1200-monthly-periods"])
    assert judged((credit.LONG_NUMBERS,)) == ("passed", {}, [])
    assert "failed" in catalogue.evidence(product, GEFI_PIN, key)["capabilities"][0]["refused"][0]


def test_four_plain_mortgages_stop_the_credit_loss_kernel(product: Path) -> None:
    """Three are answered rightly, the fourth stops it. In the copy without the limit all of them come out right."""
    item = next(c for c in catalogue.CAPABILITIES if c.model == "GF-M81")
    asked = [credit.mortgages(count) for count in (3, 4, 20)]
    right = [item.oracles[0].answer(value)["value"] for value in asked]
    found = {}
    for name, edits in {"pinned": (), "without_limit": (credit.LONG_NUMBERS,)}.items():
        engine = catalogue.PinnedProduct(product, edits)
        try:
            found[name] = engine.batch([("GF-M81/expected-loss", value) for value in asked])
        finally:
            engine.close()
    assert capability._differences(right[0], found["pinned"][0]["value"], {}) == []
    assert found["pinned"][1:] == [{"error": "CRASH:ValueError"}] * 2
    for wanted, answer in zip(right, found["without_limit"], strict=True):
        assert capability._differences(wanted, answer["value"], {}) == []


def test_what_the_documents_leave_open_about_credit_is_what_the_product_does(product: Path) -> None:
    """Not a judgement. When the product changes one of these, somebody has to look at the list again."""
    rows = {c["operation"]: c for c in load(ROOT / "cases" / "quant" / "credit.v1.json")["unscored"]}
    names = ("GF-M81/expected-loss", "GF-M48/schedule")
    engine = catalogue.PinnedProduct(product)
    try:
        blocked, late = engine.batch([(name, rows[name]["input"]) for name in names])
    finally:
        engine.close()
    assert blocked["value"]["computationStatus"] == "blocked"
    assert late == {"error": "DRAW_NOT_PERMITTED"}


def test_the_further_models_see_every_seeded_fault(product: Path) -> None:
    out = catalogue.faults(product)
    assert (out["state"], out["missed"], len(out["rows"])) == ("passed", [], 34)


def test_evidence_is_bound_to_the_commit_that_holds_the_kernels(product: Path) -> None:
    held = catalogue.evidence(product, GEFI_PIN, sweep=20)
    assert (held["state"], held["qualified"], len(held["capabilities"])) == ("verified_synthetic", False, 11)
    assert held["source"]["commit"] == GEFI_PIN
    with pytest.raises(EvalError, match="product_blob_unavailable"):
        catalogue.evidence(product, "0" * 40)


def test_the_committed_dossier_replays_from_the_product(product: Path) -> None:
    held = load(ROOT / "eval" / "evidence" / "gf-m38-dossier.v1.json")
    path = "platform/docs/financial/model-evidence-register.json"
    view = studies.read_register(engines.blob(product, GEFI_PIN, path), commit=GEFI_PIN)
    assert release.dossier(product, view, at="2026-12-27T00:00:00Z") == held


def test_an_explanation_of_the_reference_also_holds_for_the_product(product: Path) -> None:
    held = explanations.receipt()
    engine = engines.ProductEngine(product)
    try:
        (answer,) = engine.batch([("GF-M38", explanations.example_input())])
    finally:
        engine.close()
    body = {**{k: v for k, v in held.items() if k != "digest"}, "engine": engine.authority, "answer": answer["value"]}
    own = {**body, "source_digest": engine.digest}
    own["digest"] = digest(own)
    item = explanations.question(own)
    claims = explanations.explained(explanations.question(held), held)["claims"]
    given = explanations.frame(item, state="answered", claims=claims)
    assert explanation.judge(item, given, explanations.world(own))["state"] == "accepted"


def test_three_futures_of_one_company(product: Path) -> None:
    book, manifest = futures.book(), venture.load_cases()["manifest"]
    engine = engines.ProductEngine(product)
    space = manifest["workspace"]
    try:
        report = futures.run(manifest, book["scenarios"], engine, workspace=space)
        assert futures.judge(report, book["expected"]) == []
        assert futures.verify(report, manifest, book["scenarios"], engine, workspace=space) == []
    finally:
        engine.close()
    assert (report["authority"], report["state"], report["qualified"]) == ("product_kernel", "reconciled", False)
