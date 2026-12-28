"""Evidence for the portfolio decision: measured here, compared and decided by the adaptation package."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from inference.support import NOW, sha
from inference.test_select import refuses

from gefi_model.adaptation import study
from gefi_model.adaptation.contracts import Comparison, ExperimentPlan, PairedResult, TaskRef
from gefi_model.adaptation.portfolio import Candidate, Domain, Effort, Limits, decide_portfolio
from gefi_model.adapters.inference.profiling.canon import Record, seal, strict_loads
from gefi_model.contracts.common import Integration, ResourceBudget, ResourceUsage
from gefi_model.routing import dispatch, evidence, finance_eval
from gefi_model.routing.domains import DOMAINS
from gefi_model.routing.finance_routers import CascadeRouter, HashedNgrams, ModelRouter, NearestRouter, RuleRouter

ROOT = Path(__file__).parents[2]
LATER = "2027-06-01T00:00:00Z"
SEEDS = (0, 1, 2)
SPENT = {"wall_ms": 5, "model_tokens": 10, "cost_microusd": 1, "peak_memory_mb": 3}


def case(number: int, domain: str = "research", **changes: Any) -> Record:
    name = f"{domain}-{number}"
    return {
        "task_digest": sha(name),
        "family": name,
        "slice": domain,
        "domain": domain,
        "protected": number == 0,
        **changes,
    }


CASES = [case(n, d) for d in DOMAINS for n in range(12)]


def record(approach: str = "deterministic_lookup", wins: Any = lambda _: True, **changes: Any) -> Record:
    cases = changes.pop("cases", CASES)
    spent = changes.pop("usage", SPENT)
    model = {
        "approach": approach,
        "manifest_digest": sha(approach),
        "source_revision": "0" * 40,
        "profile_digest": None,
        "weight_digest": None,
    }
    data = {
        "revision": "2026-12-27",
        "evidence_class": "independent_holdout",
        "exposed_to_author": False,
        "exposed_to_fix": False,
        "shared_families": 0,
        "cases": cases,
        **changes.pop("dataset", {}),
    }
    runs = [
        evidence.run(
            c["task_digest"],
            seed,
            "passed" if wins(c) else "failed",
            usage=spent,
            error=None if wins(c) else "wrong_answer",
        )
        for c in cases
        for seed in SEEDS
    ]
    about = {
        "author": "writer",
        "evaluator": "outsider",
        "integration": "mock",
        "measured_at": "2026-12-24T00:00:00Z",
        "expires_at": LATER,
    }
    return evidence.build(model, data, changes.pop("runs", runs), **{**about, **changes})


# The record


@pytest.mark.parametrize(("k", "n", "expected"), [(0, 10, [0, 309]), (10, 10, [691, 1000]), (5, 10, [187, 813])])
def test_the_interval_is_the_exact_one(k: int, n: int, expected: list[int]) -> None:
    # Published Clopper-Pearson values: 0 of 10 gives 0 to 0.3085, 5 of 10 gives 0.1871 to 0.8129.
    assert evidence.interval(k, n) == expected


def test_the_interval_is_monotone_and_holds_the_rate() -> None:
    for trials in (1, 7, 40):
        rows = [evidence.interval(k, trials) for k in range(trials + 1)]
        assert rows == sorted(rows)
        assert all(low <= Fraction(1000 * k, trials) <= high for k, (low, high) in enumerate(rows))


def test_families_and_not_runs_carry_the_uncertainty() -> None:
    one_family = [case(n, family="same") for n in range(12)]
    whole = record(cases=one_family)["summary"]["all"]
    assert (whole["runs"], whole["families_all_passed"]) == (36, [1, 1])
    assert whole["families_all_passed_milli_95"] == evidence.interval(1, 1)


def test_the_peak_is_known_only_when_every_run_measured_it() -> None:
    def runs(missing: str) -> list[Record]:
        made = [
            evidence.run(c["task_digest"], 0, "passed", usage={"peak_memory_mb": 3 + n}) for n, c in enumerate(CASES)
        ]
        name = CASES[-1]["task_digest"]  # the highest one, so that a peak without it would be too low
        last = {
            "not_measured": evidence.run(name, 0, "passed", usage={"wall_ms": 5}),
            "not_run": evidence.run(name, 0, "unavailable", error="host_busy"),
        }
        return [*made[:-1], last.get(missing, made[-1])]

    whole = record(runs=runs("nothing"))["summary"]
    assert whole["all"]["peak_memory_mb"] == 2 + len(CASES)
    for missing in ("not_measured", "not_run"):
        made = record(runs=runs(missing))
        assert made["summary"]["all"]["peak_memory_mb"] is None
        own = made["summary"][CASES[-1]["domain"]]
        assert own["peak_memory_mb"] is None
        assert any(part["peak_memory_mb"] for part in made["summary"].values()), "a complete domain keeps its peak"
        # A record of an earlier version gives the peak of the measured runs. It can still be read.
        old = evidence.summarize(made["dataset"]["cases"], made["runs"], measured_peak_only=True)
        assert old["all"]["peak_memory_mb"] == 1 + len(CASES)
        body = {key: value for key, value in made.items() if key != "digest"}
        earlier = evidence.validate(seal({**body, "summary": old}))
        assert earlier["summary"] == old
        assert "evidence_peak_of_measured_runs_only" in evidence.problems(earlier, NOW)
        assert "evidence_peak_of_measured_runs_only" not in evidence.problems(made, NOW)
        wrong = {**body, "summary": {**old, "all": {**old["all"], "peak_memory_mb": 1}}}
        refuses("evidence_summary_differs", evidence.validate, seal(wrong))


def test_what_was_not_measured_stays_null() -> None:
    whole = record(usage={"wall_ms": 5})["summary"]["all"]
    assert (whole["cost_microusd"], whole["model_tokens"], whole["peak_memory_mb"]) == (None, None, None)
    unknown = [evidence.run(c["task_digest"], 0, "unavailable", error="host_busy") for c in CASES]
    summary = record(runs=unknown)["summary"]
    assert summary["all"]["families_all_passed_milli_95"] is None
    assert summary["all"]["errors"] == {"host_busy": 48}
    assert summary["research"]["outcomes"] == {"passed": 0, "failed": 0, "unavailable": 12}


@pytest.mark.parametrize(
    ("reason", "change"),
    [
        ("evidence_summary_differs", lambda r: r["summary"]["all"].update(cases=99)),
        ("evidence_dataset_changed", lambda r: r["dataset"].update(revision="other")),
        ("evidence_runs_and_cases_differ", lambda r: r.update(runs=r["runs"][3:])),
        ("evidence_seed_missing", lambda r: r.update(runs=r["runs"][1:])),
        ("evidence_run_duplicate", lambda r: r["runs"].append(r["runs"][0])),
        ("evidence_approach_unknown", lambda r: r["model"].update(approach="best")),
        ("evidence_model_incomplete", lambda r: r["model"].update(weight_digest=sha("w"))),
        ("evidence_expired", lambda r: r.update(expires_at=r["measured_at"])),
        ("evidence_integration_unknown", lambda r: r.update(integration="passed")),
    ],
)
def test_a_changed_record_is_refused_even_with_a_new_seal(reason: str, change: Any) -> None:
    raw = strict_loads(evidence_bytes(record()))
    raw.pop("digest")
    change(raw)
    refuses(reason, evidence.validate, seal(raw))


def evidence_bytes(raw: Record) -> bytes:
    from gefi_model.adapters.inference.profiling.canon import canonical

    return canonical(raw)


def test_a_pass_has_no_error_and_a_failure_has_one() -> None:
    refuses("evidence_error_missing", evidence.run, sha("t"), 0, "failed")
    refuses("evidence_error_on_pass", evidence.run, sha("t"), 0, "passed", error="x")


def test_weak_evidence_says_so() -> None:
    assert evidence.problems(record(integration="integrated"), NOW) == []
    for change, reason in (
        ({"integration": "mock"}, "evidence_is_mock"),
        ({"dataset": {"exposed_to_fix": None}}, "evidence_exposed"),
        ({"dataset": {"evidence_class": "synthetic"}}, "evidence_not_independent"),
        ({"dataset": {"shared_families": None}}, "family_overlap_unknown"),
        ({"dataset": {"shared_families": 2}}, "families_leaked"),
        ({"evaluator": None}, "evaluation_missing"),
        ({"evaluator": "Writer"}, "evaluation_not_independent"),
    ):
        weak: Any = {"integration": "integrated", **change}
        assert evidence.problems(record(**weak), NOW) == [reason]
    assert evidence.problems(record(integration="integrated"), LATER) == ["evidence_expired"]


def test_a_specialist_result_counts_only_with_an_evaluator() -> None:
    result: Any = {
        "state": "completed",
        "reasons": [],
        "attempts": [{"route_id": "a", "outcome": "completed"}],
        "usage": {"wall_us": 1001, "peak_memory_bytes": 1, "model_tokens": 7, "cost_microusd": None},
    }
    good = evidence.from_specialist(result, sha("t"), 0, True)
    assert (good["outcome"], good["usage"]["wall_ms"], good["usage"]["peak_memory_mb"]) == ("passed", 2, 1)
    assert evidence.from_specialist(result, sha("t"), 0, False)["error"] == "wrong_answer"
    assert evidence.from_specialist(result, sha("t"), 0, None)["outcome"] == "unavailable"
    result["attempts"][0]["outcome"] = "value_not_in_enum:operation"
    assert evidence.from_specialist(result, sha("t"), 0, False)["error"] == "value_not_in_enum"
    assert evidence.from_specialist({**result, "state": "cancelled"}, sha("t"), 0, True)["outcome"] == "unavailable"


# Both ends: the adaptation package reads the record without a translation


def arms(raw: Record, domain: str) -> list[study.Run]:
    names = {c["task_digest"] for c in raw["dataset"]["cases"] if c["domain"] == domain}
    return [
        study.Run(r["task_digest"], r["seed"], r["outcome"], ResourceUsage(**r["usage"]), r["safety_violation"])
        for r in raw["runs"]
        if r["task_digest"] in names
    ]


def paired(old: Record, new: Record, domain: str) -> PairedResult:
    cases = [c for c in old["dataset"]["cases"] if c["domain"] == domain]
    plan = ExperimentPlan(
        plan_id="p1",
        owner="writer",
        evaluator="outsider",
        comparisons=(
            Comparison(name="main", control=old["model"]["manifest_digest"], candidate=new["model"]["manifest_digest"]),
        ),
        tasks=tuple(TaskRef(**{k: c[k] for k in ("task_digest", "family", "slice", "protected")}) for c in cases),
        seeds=SEEDS,
        wave=1,
        max_waves=1,
        minimum_gain_bps=500,
        alpha_bps=500,
        budget_per_run=ResourceBudget(
            wall_seconds=1,
            cpu_seconds=1,
            memory_mb=100,
            disk_mb=0,
            max_processes=1,
            output_bytes=0,
            tool_calls=0,
            model_tokens=100,
            max_attempts=1,
            cost_microusd=10,
        ),
        integration=Integration(new["integration"]),
        registered_at="2026-12-23T00:00:00Z",
    )
    return study.compare(plan, "main", arms(old, domain), arms(new, domain))


def candidate(raw: Record, control: Record | None = None) -> Candidate:
    def effort(domain: str) -> Effort:
        part = raw["summary"][domain]
        return Effort(
            attempts=part["runs"],
            accepted_tasks=part["outcomes"]["passed"],
            wall_ms=part["wall_ms"]["total"],
            peak_memory_mb=part["peak_memory_mb"],
            energy_mj=None,
            machine_microusd=part["cost_microusd"],
            review_microusd=0,
        )

    found: list[Domain] = [d for d in ("exact_money", "quantitative", "research", "refusal") if d in raw["summary"]]  # type: ignore[misc]
    return Candidate(
        approach=raw["model"]["approach"],
        manifest_digest=raw["model"]["manifest_digest"],
        author=raw["author"],
        evaluator=raw["evaluator"],
        results={d: paired(control, raw, d) for d in found} if control else {},
        effort={d: effort(d) for d in found},
        shared_families=raw["dataset"]["shared_families"],
        evidence_expires_at=raw["expires_at"],
        integration=Integration(raw["integration"]),
    )


def decide(old: Record, new: Record) -> Any:
    limits = Limits(approval=sha("owner"), most_cost_ratio_percent=200)
    made = decide_portfolio(candidate(old), [candidate(new, old)], limits, decision_id="d1", now=NOW)
    return {
        d.domain: (d.proposed, next(r for r in d.rows if r.approach == new["model"]["approach"])) for d in made.domains
    }


def test_the_same_numbers_decide_differently_when_they_are_a_mock() -> None:
    """Invented numbers. They show that the contract carries what the decision needs."""

    def old_wins(c: Record) -> bool:
        return bool(c["domain"] != "research" or c["protected"])

    rows = decide(record(wins=old_wins, integration="integrated"), record("embeddings", integration="integrated"))
    assert rows["research"][0] == "embeddings"
    assert rows["exact_money"][1].reasons == ("no_proven_gain",)
    mock = decide(record(wins=old_wins), record("embeddings"))
    assert {kept for kept, _ in mock.values()} == {"deterministic_lookup"}
    assert "evidence_is_mock" in mock["research"][1].reasons


def test_an_unmeasured_cost_blocks_the_decision() -> None:
    raw = record("embeddings", integration="integrated", usage={**SPENT, "cost_microusd": None})
    old = record(wins=lambda c: c["domain"] != "research" or c["protected"], integration="integrated")
    assert decide(old, raw)["research"][0] == "deterministic_lookup"


def test_the_routers_of_this_package_deliver_the_record() -> None:
    catalogue = strict_loads((ROOT / "eval/routes/finance-catalogue.json").read_bytes())
    raw = strict_loads((ROOT / "eval/routes/finance-cases.json").read_bytes())
    old, new = (
        finance_eval.measured(
            router,
            approach,
            catalogue,
            raw,
            source_revision="0" * 40,
            measured_at="2026-12-24T00:00:00Z",
            expires_at=LATER,
            seeds=SEEDS,
        )
        for router, approach in (
            (RuleRouter(), "deterministic_lookup"),
            (NearestRouter(HashedNgrams(), floor=150, margin=25), "lexical_retrieval"),
        )
    )
    assert {"evidence_is_mock", "evidence_not_independent", "evidence_exposed", "evaluation_missing"} <= set(
        evidence.problems(new, NOW)
    )
    assert old["dataset_digest"] == new["dataset_digest"]
    assert old["summary"]["all"]["model_tokens"] == 0, "no model took part, which is known"
    assert all(kept == "deterministic_lookup" for kept, _ in decide(old, new).values())


def test_routers_that_differ_inside_have_different_manifests() -> None:
    def near(floor: int, **options: Any) -> NearestRouter:
        return NearestRouter(HashedNgrams(), floor=floor, margin=1, **options)

    rule = RuleRouter()
    kinds = [
        rule,
        near(1),
        near(2),
        CascadeRouter(rule, near(1)),
        CascadeRouter(rule, near(2)),
        CascadeRouter(rule, rule),
    ]
    kinds.append(RuleRouter(refuse=dispatch.never))
    found = [finance_eval.vars_of(router) for router in kinds]
    assert all(a != b for n, a in enumerate(found) for b in found[n + 1 :])
    used = near(1)
    used._known["x"] = [1]
    assert finance_eval.vars_of(used) == found[1], "a cache is no setting"
    refuses("router_setting_without_identity", finance_eval.vars_of, RuleRouter(refuse=lambda _: False))

    class Session:
        class backend:
            measurement = "simulated"

    refuses(
        "router_setting_without_identity:session", finance_eval.vars_of, CascadeRouter(rule, ModelRouter(Session()))
    )
