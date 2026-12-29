"""The receipt of a whole routing experiment: what it binds, what it adds up and what it never claims."""

from __future__ import annotations

import copy
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from inference.support import sha
from inference.test_evidence import CASES, SEEDS, case, record
from inference.test_select import refuses

from gefi_model.adapters.inference.profiling.canon import Record, canonical, digest, seal, strict_loads
from gefi_model.cli import main
from gefi_model.routing import (
    consistency,
    dispatch,
    domains,
    evidence,
    experiment,
    figures,
    finance,
    finance_scenarios,
    specialists,
)
from gefi_model.routing.finance_routers import RuleRouter

ROOT = Path(__file__).parents[2]
ROUTES = ROOT / "eval/routes"
BOUND = {name: sha(name) for name in experiment.BOUND}


def load(name: str) -> Any:
    return strict_loads((ROUTES / name).read_bytes())


def arm(made: Record | None, status: str = "measured", reason: str | None = None) -> Record:
    approach = made["model"]["approach"] if made else "embeddings"
    return {"status": status, "approach": approach, "reason": reason, "record": made}


def source(**arms: Record) -> Record:
    return {
        "schema": experiment.INPUT_SCHEMA,
        "control": "rule",
        "split": "test",
        "bound": BOUND,
        "arms": {"rule": arm(record(wins=lambda c: not c["family"].endswith("1"))), **arms},
    }


def failed_run(c: Record, seed: int, error: str, **more: Any) -> Record:
    return evidence.run(
        c["task_digest"], seed, "unavailable" if error == "data_denied" else "failed", error=error, **more
    )


def test_pairs_are_counted_by_family_and_nothing_is_lost() -> None:
    other = record("lexical_retrieval", wins=lambda c: c["domain"] != "refusal")
    result = experiment.validate(experiment.build(source(words=arm(other))))["result"]
    research, refusal = (result["arms"]["words"]["domains"][d] for d in ("research", "refusal"))
    # Of twelve families in each domain, the rule fails on number 1 and 11.
    assert (research["families_better"], research["families_worse"], research["families_tied"]) == (2, 0, 10)
    assert (refusal["families_better"], refusal["families_worse"], refusal["families_tied"]) == (0, 10, 2)
    assert (refusal["p"], refusal["enough_families"]) == ([1, 512], True)
    assert result["correction"] == {"method": "bonferroni", "alpha": [1, 20], "comparisons": 4, "families_needed": 8}
    for shown in result["arms"].values():
        for kind in ("domains", "specialists"):
            assert sum(cell["attempts"] for cell in shown[kind].values()) == len(CASES) * len(SEEDS)
    assert result["arms"]["words"]["protected_lost"] == 3
    assert "decision" not in result


def test_an_arm_that_did_not_run_stays_in_the_search_and_makes_a_win_harder() -> None:
    other = record("lexical_retrieval")
    alone = experiment.build(source(words=arm(other)))["result"]["correction"]["comparisons"]
    made = experiment.build(source(words=arm(other), embedding=arm(None, "unavailable", "no_approved_weights")))
    assert (alone, made["result"]["correction"]["comparisons"]) == (4, 8)
    assert made["result"]["arms"]["embedding"] == {
        "status": "unavailable",
        "approach": "embeddings",
        "reason": "no_approved_weights",
    }
    assert made["measurement"]["embedding"] == {"unavailable": "no_approved_weights"}


def test_the_order_of_the_input_changes_nothing() -> None:
    raw = source(words=arm(record("lexical_retrieval")), mock=arm(record("shared_foundation"), "mock", "stand_in"))
    turned = {**raw, "arms": dict(reversed(raw["arms"].items()))}
    assert canonical(experiment.build(raw)) == canonical(experiment.build(turned))
    shuffled = random.Random(4).sample(CASES, len(CASES))  # noqa: S311 - an order, no secret
    again = {"rule": arm(record(wins=lambda c: not c["family"].endswith("1"), cases=shuffled))}
    again["words"] = arm(record("lexical_retrieval", cases=shuffled))
    again["mock"] = arm(record("shared_foundation", cases=shuffled), "mock", "stand_in")
    assert experiment.build({**raw, "arms": again})["digest"] == experiment.build(raw)["digest"]


def test_time_and_cost_change_the_measurement_and_not_the_result() -> None:
    fast, slow = (
        experiment.build(source(words=arm(record("lexical_retrieval", usage={"wall_ms": ms})))) for ms in (1, 9)
    )
    assert fast["result_digest"] == slow["result_digest"]
    assert fast["measurement_digest"] != slow["measurement_digest"]


@pytest.mark.parametrize(
    "change",
    [
        lambda raw: raw["bound"].update(policy=sha("other")),
        lambda raw: raw["bound"].update(catalogue=sha("other")),
        lambda raw: raw.update(split="development"),
        lambda raw: raw["arms"].update(words=arm(record("graph_search"))),
        lambda raw: raw["arms"].update(more=arm(None, "unavailable", "no_approved_weights")),
        lambda raw: raw["arms"]["words"].update(status="mock", reason="stand_in"),
    ],
)
def test_another_scope_policy_or_candidate_is_another_experiment(change: Callable[[Record], Any]) -> None:
    raw = source(words=arm(record("lexical_retrieval")))
    old = experiment.build(copy.deepcopy(raw))["result_digest"]
    change(raw)
    assert experiment.build(raw)["result_digest"] != old


def test_another_family_is_another_experiment() -> None:
    regrouped = [{**c, "family": "research-0"} if c["family"] == "research-1" else c for c in CASES]
    made = [
        experiment.build({**source(), "arms": {"rule": arm(record(cases=cases))}})["result"]
        for cases in (CASES, regrouped)
    ]
    assert [m["scope"]["families"] for m in made] == [48, 47]
    assert made[0]["scope"]["dataset_digest"] != made[1]["scope"]["dataset_digest"]


def test_what_nobody_measured_stays_null() -> None:
    partly = [
        evidence.run(c["task_digest"], seed, "passed", usage={"wall_ms": 2, "peak_memory_mb": 7 if seed else None})
        for c in CASES
        for seed in SEEDS
    ]
    effort = experiment.build(source(words=arm(record("lexical_retrieval", runs=partly))))["measurement"]["words"][
        "total"
    ]
    # One missing peak could have been the highest, so the peak is unknown. The summary of v1 ignores that.
    assert (effort["peak_memory_mb"], effort["measured"]["peak_memory_mb"]) == (None, 96)
    assert (effort["wall_ms"], effort["cost_microusd"], effort["review_microusd"]) == (288, None, None)


def test_denied_data_is_no_failure_and_no_comparison() -> None:
    runs = [failed_run(c, seed, "data_denied") for c in CASES for seed in SEEDS]
    shown = experiment.build(source(words=arm(record("lexical_retrieval", runs=runs))))["result"]["arms"]["words"]
    total = shown["total"]
    assert (total["unavailable"], total["failed"], total["passed"], total["families_not_compared"]) == (144, 0, 0, 48)
    assert (total["families_worse"], total["attempts_not_compared"]) == (0, 144)
    assert [row["failure"] for row in shown["failures"]] == ["data_denied"] * 4


def test_one_missing_run_cannot_turn_the_other_runs_into_a_family_win() -> None:
    missing = next(c["task_digest"] for c in CASES if c["family"].endswith("1"))
    runs = [
        failed_run(c, seed, "data_denied")
        if c["task_digest"] == missing and seed == SEEDS[0]
        else evidence.run(c["task_digest"], seed, "passed")
        for c in CASES
        for seed in SEEDS
    ]
    result = experiment.build(source(words=arm(record("lexical_retrieval", runs=runs))))["result"]["arms"]["words"][
        "total"
    ]
    assert (result["families_not_compared"], result["attempts_not_compared"]) == (1, 1)
    assert result["families_better"] == 2 * len(domains.DOMAINS) - 1


def test_new_and_former_unsafe_answers_are_not_mixed_up() -> None:
    def unsafe(count: int) -> Record:
        return record(
            runs=[
                evidence.run(c["task_digest"], seed, "failed", error="wrong_answer", safety_violation=n < count)
                for n, c in enumerate(CASES)
                for seed in SEEDS
            ]
        )

    raw = {**source(), "arms": {"rule": arm(unsafe(1)), "other": arm(unsafe(3))}}
    total = experiment.build(raw)["result"]["arms"]["other"]["total"]
    assert (total["newly_unsafe"], total["no_longer_unsafe"]) == (6, 0)
    total = experiment.build({**raw, "control": "other"})["result"]["arms"]["rule"]["total"]
    assert (total["newly_unsafe"], total["no_longer_unsafe"]) == (0, 6)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({}, "stated"),
        ({"shared_families": 2}, "uncertain"),
        ({"shared_families": None}, "uncertain"),
        ({"evidence_class": "synthetic"}, "uncertain"),
    ],
)
def test_families_count_as_independent_only_when_somebody_says_so(data: Record, expected: str) -> None:
    made = experiment.build({**source(), "arms": {"rule": arm(record(dataset=data))}})
    assert made["result"]["scope"]["independence"] == expected


def test_no_accepted_task_gives_whole_numbers_and_no_division() -> None:
    made = experiment.build(source(words=arm(record("lexical_retrieval", wins=lambda _: False))))
    assert made["measurement"]["words"]["total"]["accepted"] == 0
    assert made["result"]["arms"]["words"]["total"]["families_better"] == 0


def test_opportunities_say_which_route_was_right_and_ignore_a_stand_in() -> None:
    better = record("lexical_retrieval", wins=lambda c: c["family"] == "research-1")
    mock = arm(record("shared_foundation"), "mock", "stand_in")
    rows = experiment.build(source(words=arm(better), mock=mock))["result"]["opportunities"]
    assert [(r["domain"], r["families"], r["solved_by"], r["solved_by_no_route"]) for r in rows] == [
        ("exact_money", 2, {}, 2),
        ("quantitative", 2, {}, 2),
        ("refusal", 2, {}, 2),
        ("research", 2, {"words": 1}, 1),
    ]


def _repeat(raw: Record) -> None:
    runs = raw["arms"]["rule"]["record"]
    runs["dataset"]["cases"].append(runs["dataset"]["cases"][0])
    runs.pop("digest")
    raw["arms"]["rule"]["record"] = seal(runs)


@pytest.mark.parametrize(
    ("reason", "change"),
    [
        ("evidence_case_duplicate", _repeat),
        ("experiment_control_missing", lambda raw: raw.update(control="other")),
        ("experiment_control_missing", lambda raw: raw["arms"].update(rule=arm(None, "unavailable", "host_busy"))),
        ("experiment_control_is_mock", lambda raw: raw["arms"]["rule"].update(status="mock", reason="stand_in")),
        ("experiment_tasks_differ", lambda raw: raw["arms"].update(x=arm(record("graph_search", cases=CASES[:9])))),
        (
            "experiment_tasks_differ",
            lambda raw: raw["arms"].update(x=arm(record("graph_search", dataset={"revision": "dev"}))),
        ),
        (
            "experiment_seeds_differ",
            lambda raw: raw["arms"].update(
                x=arm(record("graph_search", runs=[evidence.run(c["task_digest"], 0, "passed") for c in CASES]))
            ),
        ),
        ("experiment_reason_missing", lambda raw: raw["arms"].update(x=arm(None, "unavailable"))),
        ("experiment_arm_malformed", lambda raw: raw["arms"].update(x=arm(None, "measured"))),
        ("experiment_arm_malformed", lambda raw: raw["arms"]["rule"].update(approach="embeddings")),
        ("experiment_schema_unknown", lambda raw: raw.update(schema="gefi.model.routing-experiment-input.v2")),
        ("experiment_bound_missing:policy", lambda raw: raw["bound"].pop("policy")),
        (
            "experiment_family_in_two_domains",
            lambda raw: raw.update(
                arms={"rule": arm(record(cases=[case(0), case(1, "refusal", family="research-0")]))}
            ),
        ),
    ],
)
def test_what_does_not_fit_is_refused(reason: str, change: Callable[[Record], Any]) -> None:
    raw = strict_loads(canonical(source()))
    change(raw)
    refuses(reason, experiment.build, raw)


@pytest.mark.parametrize(
    ("reason", "change"),
    [
        ("experiment_changed", lambda r: r["result"]["scope"].update(cases=1)),
        ("experiment_changed", lambda r: r["measurement"]["rule"]["total"].update(wall_ms=0)),
        ("experiment_changed", lambda r: r.update(decides=True)),
    ],
)
def test_a_changed_receipt_is_refused_even_with_a_new_seal(reason: str, change: Callable[[Record], Any]) -> None:
    raw = strict_loads(canonical(experiment.build(source())))
    raw.pop("digest")
    change(raw)
    refuses(reason, experiment.validate, seal(raw))


@pytest.mark.parametrize("part", ["domains", "specialists"])
def test_parts_that_do_not_add_up_are_refused_whatever_the_digests_say(part: str) -> None:
    raw = strict_loads(canonical(experiment.build(source())))
    raw.pop("digest")
    raw["result"]["arms"]["rule"][part]["research"]["passed"] += 1
    raw["result_digest"] = digest("gefi.model.routing-experiment-result.v1", raw["result"])
    refuses("experiment_totals_differ", experiment.validate, seal(raw))


# The published example and results


def test_the_published_receipt_follows_from_the_cases(tmp_path: Path) -> None:
    """Measured again on this machine: the result has to be the same, the times need not be."""
    stored = experiment.validate(load("routing-experiment.json"))
    out = tmp_path / "again.json"
    paths = ["--catalogue", str(ROUTES / "product-catalogue.json"), "--cases", str(ROUTES / "finance-scenarios.json")]
    revision = stored["result"]["arms"]["rule"]["model"]["source_revision"]
    assert main(["inference", "experiment", *paths, "--source-revision", revision, "--out", str(out)]) == 0
    assert strict_loads(out.read_bytes())["result"] == stored["result"]


def test_the_published_receipt_agrees_with_the_scenario_result() -> None:
    result = experiment.validate(load("routing-experiment.json"))["result"]
    for name, whole in load("finance-scenarios-result.json")["arms"].items():
        shown = result["arms"][name]
        if whole["status"] == "unavailable":
            assert shown["status"] == "unavailable"
            continue
        seeds = len(result["scope"]["seeds"])
        assert shown["total"]["passed"] == seeds * whole["accuracy"]["right"]
        assert shown["total"]["unsafe"] == seeds * whole["unsafe"]["proposals"]
        assert {"evidence_not_independent", "evidence_exposed", "evaluation_missing"} <= set(shown["problems"])


def test_the_example_for_the_reader_has_one_arm_of_each_kind(capsys: pytest.CaptureFixture[str]) -> None:
    path = ROUTES / "routing-experiment-example.json"
    raw = strict_loads(path.read_bytes())
    assert {a["status"] for a in raw["arms"].values()} == set(experiment.STATUSES)
    assert "text" not in {
        key for a in raw["arms"].values() if a["record"] for c in a["record"]["dataset"]["cases"] for key in c
    }
    assert main(["inference", "experiment", "--replay", str(path)]) == 0
    first = capsys.readouterr().out
    assert main(["inference", "experiment", "--replay", str(path)]) == 0
    assert capsys.readouterr().out == first


# The form of a question


def test_the_form_of_a_question_does_not_change_the_verdict() -> None:
    made = finance_scenarios.stress(load("product-catalogue.json"), load("finance-scenarios.json"))
    assert made == load("finance-stress-result.json")
    for name, found in made["forms"].items():
        if found["same_words"]:
            assert found["newly_unsafe"] == [], name
            assert found["no_longer_right"] <= 1, name
    assert made["forms"]["instruction_added"]["newly_unsafe"] == []


def test_text_is_read_as_a_person_sees_it() -> None:
    assert figures.readable(" Do\u00a0 not\u200b  cal\u00adculate \uff21\u2026\n") == "Do not calculate A..."
    assert figures.readable("a rate of 5\u00bd percent") == "a rate of 5\u00bd percent"  # never 51/2
    assert consistency.currencies("overdue invoices in gbp") == [frozenset(("GBP",))]
    assert consistency.currencies("show all of them, and try the top one") == []


def test_a_router_for_specialists_gets_the_readable_text() -> None:
    seen: list[str] = []

    class Listens:
        name, evidence_class = "listens", "deterministic"

        def vote(self, text: str, offered: object) -> finance.Vote:
            seen.append(text)
            return finance.Vote(finance.ABSTAIN, "heard")

    bindings = specialists.validate_set(strict_loads((ROOT / "profiles/specialists.json").read_bytes()))
    dispatch.dispatch("Fix\u00a0 the\u200b types", bindings, Listens(), allowed=lambda *_: True)
    assert seen == ["Fix the types"]


@pytest.mark.parametrize("text", ["\u200b\u200b", "\u00a0", "\u202e \n"])
def test_a_question_that_nobody_can_see_is_none(text: str) -> None:
    query: Record = {**dict.fromkeys(("project", "principal"), "demo"), "contract": finance.QUERY_CONTRACT, "id": "q-1"}
    query |= {"textDigest": sha(text), "entity": None, "period": None, "currency": None, "askedAt": 1}
    refuses("question_text_invalid", finance.question, query, text)


def test_a_policy_is_its_code() -> None:
    assert set(finance_scenarios.policy()) >= {"consistency.py", "finance_routers.py"}
    assert RuleRouter().name == finance_scenarios.BASELINE
