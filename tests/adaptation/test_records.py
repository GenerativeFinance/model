"""Import of routing measurements (issue #125). The runtime's own code writes the records; every number is invented."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import FAR, NOW, PAST, H, refuses
from pydantic import ValidationError

from gefi_model.adaptation.contracts import Comparison, ExperimentPlan, TaskRef
from gefi_model.adaptation.ledger import DecisionLedger
from gefi_model.adaptation.portfolio import DOMAINS, Limits
from gefi_model.adaptation.records import Imported, RoutingImport, import_records, limits_digest, read_record
from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.cli import main
from gefi_model.contracts.common import Integration, ResourceBudget
from gefi_model.routing import evidence, finance_eval
from gefi_model.routing.finance_routers import HashedNgrams, NearestRouter, RuleRouter

Raw = dict[str, Any]
EARLIER = "2025-12-01T00:00:00Z"
SEEDS = (0, 1, 2)
SPENT = {"wall_ms": 5, "peak_memory_mb": 3, "model_tokens": 10, "cost_microusd": 7}
LIMITS = Limits(approval=H("owner"), most_cost_ratio_percent=200)
BUDGET = ResourceBudget(
    wall_seconds=1, cpu_seconds=1, memory_mb=100, disk_mb=0, max_processes=1, output_bytes=0, tool_calls=0,
    model_tokens=100, max_attempts=1, cost_microusd=100,
)  # fmt: skip
BASE, WORDS, VECTORS = "deterministic_lookup", "lexical_retrieval", "embeddings"


def cases(families: int = 12, variants: int = 1) -> list[Raw]:
    return [
        {
            "task_digest": H(f"{domain}-{n}-{v}"),
            "family": f"{domain}-{n}",
            "slice": domain,
            "domain": domain,
            "protected": n == v == 0,
        }
        for domain in DOMAINS
        for n in range(families)
        for v in range(variants)
    ]


CASES = cases()


def except_research(case: Raw) -> bool:
    """The simple route: it passes everything but research, where it only passes the protected task."""
    return bool(case["domain"] != "research" or case["protected"])


def record(approach: str = BASE, wins: Callable[[Raw], bool] = lambda _: True, **over: Any) -> Raw:
    listed, usage = over.pop("cases", CASES), over.pop("usage", SPENT)
    runs = over.pop("runs", None) or [
        evidence.run(
            c["task_digest"],
            seed,
            "passed" if wins(c) else "failed",
            usage=usage(c) if callable(usage) else usage,
            error=None if wins(c) else "wrong_answer",
        )
        for c in listed
        for seed in SEEDS
    ]
    data = {
        "revision": "r1",
        "evidence_class": "independent_holdout",
        "exposed_to_author": False,
        "exposed_to_fix": False,
        "shared_families": 0,
        "cases": listed,
        **over.pop("dataset", {}),
    }
    model = {
        "approach": approach,
        "manifest_digest": H(approach),
        "source_revision": "0" * 40,
        "profile_digest": None,
        "weight_digest": None,
        **over.pop("model", {}),
    }
    about = {
        "author": "writer",
        "evaluator": "outsider",
        "integration": "integrated",
        "measured_at": PAST,
        "expires_at": FAR,
    }
    return evidence.build(model, data, runs, **{**about, **over})


def plans(*pairs: tuple[str, str], listed: list[Raw] = CASES, **over: Any) -> dict[str, ExperimentPlan]:
    fields: dict[str, Any] = {
        "owner": "writer", "evaluator": "outsider", "seeds": SEEDS, "wave": 1, "max_waves": 1, "minimum_gain_bps": 500,
        "alpha_bps": 125, "budget_per_run": BUDGET, "integration": Integration.INTEGRATED, "registered_at": EARLIER,
        "comparisons": tuple(Comparison(name=f"{a}-{b}", control=H(a), candidate=H(b)) for a, b in pairs),
    }  # fmt: skip
    keys = ("task_digest", "family", "slice", "protected")
    return {
        d: ExperimentPlan(
            plan_id=f"plan-{d}",
            tasks=tuple(TaskRef(**{k: c[k] for k in keys}) for c in listed if c["domain"] == d),
            **{**fields, **over},
        )
        for d in DOMAINS
    }


REVIEW = {d: {"microusd": 0, "receipt_sha256": H("hours")} for d in DOMAINS}


def statement(*records: Raw, **over: Any) -> RoutingImport:
    arm = {"security_problems": [], "cost_receipt_sha256": H("meter"), "review": REVIEW, **over.pop("arm", {})}
    default = plans((BASE, WORDS), (BASE, VECTORS), (WORDS, VECTORS))
    fields = {
        "statement_id": "s1",
        "author": "writer",
        "reviewer": "reviewer",
        "plans": {d: p.to_wire() for d, p in over.pop("plans", default).items()},
        "arms": {r["digest"]: arm for r in records},
        "expires_at": FAR,
        "integration": "integrated",
        **over,
    }
    return RoutingImport.model_validate_json(json.dumps(fields))


def clean(_: str) -> tuple[str, ...]:
    return ()


def imported(*records: Raw, limits: Limits = LIMITS, rights: Any = clean, **over: Any) -> Imported:
    return import_records(records, statement(*records, **over), limits, rights, decision_id="d1", now=NOW)


def why(made: Imported, approach: str = WORDS, domain: str = "research") -> tuple[str, ...]:
    place = next(d for d in made.decision.domains if d.domain == domain)
    return next(row.reasons for row in place.rows if row.approach == approach)


def proposed(made: Imported) -> dict[str, str]:
    return {d.domain: d.proposed for d in made.decision.domains}


def reseal(raw: Raw) -> Raw:
    body = {k: v for k, v in raw.items() if k != "digest"}
    body["dataset_digest"] = sha256_hex(b"gefi.model.routing-dataset.v1\0" + canonical_bytes(body["dataset"]))
    return {**body, "digest": sha256_hex(b"gefi.model.routing-evidence.v1\0" + canonical_bytes(body))}


OLD, NEW = record(wins=except_research), record(WORDS)


def test_a_proven_gain_is_proposed_only_where_it_was_measured() -> None:
    made = imported(OLD, NEW)
    assert proposed(made) == {**dict.fromkeys(DOMAINS, BASE), "research": WORDS}
    assert why(made, domain="exact_money") == ("no_proven_gain",)
    assert made.decision.effective is False


def test_reordered_cases_keep_the_same_control_and_domain_denominators() -> None:
    reordered = reseal({
        **NEW, "dataset": {**NEW["dataset"], "cases": list(reversed(NEW["dataset"]["cases"]))},
        "runs": list(reversed(NEW["runs"])),
    })  # fmt: skip
    made = imported(OLD, reordered)
    assert made.decision == imported(NEW, OLD).decision
    assert proposed(made)["research"] == WORDS


def test_the_ledger_flags_a_proposal_whose_evidence_expired() -> None:
    expires = "2026-02-01T00:00:00Z"
    moment = NOW
    candidate = record(WORDS, expires_at=expires)
    with DecisionLedger(":memory:", clock=lambda: moment) as ledger:
        ledger.propose([OLD, candidate], statement(OLD, candidate), LIMITS, clean, actor="ann", record=True)
        moment = expires
        latest = ledger.latest()
        assert latest is not None
        assert latest[1] == ["evidence_expired"]


def test_evidence_expiring_during_import_does_not_enter_the_ledger() -> None:
    expires, moment = "2026-02-01T00:00:00Z", NOW
    candidate = record(WORDS, expires_at=expires)

    def resolve(_: str) -> tuple[str, ...]:
        nonlocal moment
        moment = expires
        return ()

    with DecisionLedger(":memory:", clock=lambda: moment) as ledger:
        refuses(
            "evidence_time_changed", ledger.propose, [OLD, candidate], statement(OLD, candidate),
            LIMITS, resolve, actor="ann", record=True,
        )  # fmt: skip
        assert ledger.latest() is None


def test_no_count_changes_on_the_way() -> None:
    """The runtime's own summary, the effort and the paired result agree."""
    made = imported(OLD, NEW)
    base, words = made.candidates
    for raw, item in ((OLD, base), (NEW, words)):
        for domain in DOMAINS:
            theirs, mine = raw["summary"][domain], item.effort[domain]
            assert (mine.attempts, mine.accepted_tasks) == (theirs["runs"], theirs["outcomes"]["passed"])
            assert (mine.wall_ms, mine.machine_microusd) == (theirs["wall_ms"]["total"], theirs["cost_microusd"])
            assert mine.energy_mj is None
    for domain in DOMAINS:
        result, theirs = words.results[domain], NEW["summary"][domain]
        assert (result.tasks, result.families) == (theirs["cases"], theirs["families"])
        shown = made.report["arms"][WORDS]["domains"][domain]
        assert shown["families_all_passed"] == theirs["families_all_passed"]
    assert words.results["research"].families_better == 11


def test_the_order_of_records_runs_and_fields_does_not_matter() -> None:
    first = imported(OLD, NEW)
    mixed = json.loads(json.dumps(NEW))
    mixed["runs"].reverse()
    mixed["dataset"]["cases"].reverse()
    mixed = reseal(dict(reversed(mixed.items())))
    assert read_record(mixed).identity == read_record(NEW).identity
    # Another order of tasks is another dataset digest, so the runtime sorts them. The two orders are not mixed here.
    again = import_records([NEW, OLD], statement(OLD, NEW), LIMITS, clean, decision_id="d1", now=NOW)
    assert (again.decision, again.inputs) == (first.decision, first.inputs)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda r: r.update(schema="gefi.model.routing-evidence.v2"), "record_unknown"),
        (lambda r: r.update(extra=1), "record_malformed"),
        (lambda r: r["runs"][0].pop("error"), "record_malformed"),
        (lambda r: r["runs"][0]["usage"].pop("cost_microusd"), "record_malformed"),
        (lambda r: r["runs"][0]["usage"].update(wall_ms="5"), "record_malformed"),
        (lambda r: r["runs"][0]["usage"].update(wall_ms=-1), "record_malformed"),
        (lambda r: r["runs"][0]["usage"].update(wall_us=1), "record_malformed"),
        (lambda r: r["runs"][0].update(outcome="failed"), "record_malformed"),
        (lambda r: r["model"].update(approach="oracle"), "record_malformed"),
        (lambda r: r["runs"].pop(), "runs_incomplete"),
        (lambda r: r["runs"].append(r["runs"][0]), "run_repeated"),
        (lambda r: r["dataset"]["cases"].append(r["dataset"]["cases"][0]), "task_repeated"),
        (lambda r: r["dataset"]["cases"][0].update(family="research-1"), "family_in_two_domains"),
        (lambda r: r["summary"]["research"].update(runs=99), "record_summary_differs"),
        (lambda r: r["summary"]["all"].update(safety_violations=False), "record_summary_differs"),
        (lambda r: r["summary"]["all"].update(cost_microusd=None), "record_summary_differs"),
        (lambda r: r["summary"].pop("refusal"), "record_summary_differs"),
        (lambda r: r.update(expires_at=EARLIER), "record_dates_impossible"),
    ],
)
def test_a_record_that_does_not_hold_together_is_refused(change: Callable[[Raw], Any], code: str) -> None:
    raw = json.loads(json.dumps(NEW))
    change(raw)
    if code not in ("record_unknown",):
        raw = reseal(raw)
    refuses(code, read_record, raw)
    made = import_records([OLD, raw], statement(OLD, NEW), LIMITS, clean, decision_id="d1", now=NOW)
    assert made.report["rejected"] == [{"record": None, "approach": None, "reasons": [code]}]
    assert set(proposed(made).values()) == {BASE}


def test_a_changed_byte_is_noticed_without_a_new_seal() -> None:
    raw = json.loads(json.dumps(NEW))
    raw["runs"][0]["seed"] = 9
    refuses("record_altered", read_record, raw)
    raw = json.loads(json.dumps(NEW))
    raw["dataset"]["shared_families"] = 1
    body = {k: v for k, v in raw.items() if k != "digest"}
    raw["digest"] = sha256_hex(b"gefi.model.routing-evidence.v1\0" + canonical_bytes(body))
    refuses("record_tasks_altered", read_record, raw)
    raw["runs"][0]["usage"]["wall_ms"] = 0.5
    refuses("record_malformed", read_record, raw)
    refuses("record_unknown", read_record, [])


def test_unknown_cost_cannot_be_omitted_from_the_decision_counters() -> None:
    raw = record(WORDS, usage={**SPENT, "cost_microusd": None})
    assert read_record(raw).runs["research"][0].usage.cost_microusd is None
    raw["summary"]["research"].pop("cost_microusd")
    refuses("record_summary_differs", read_record, reseal(raw))


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"dataset": {"evidence_class": "synthetic"}}, "evidence_is_mock"),
        ({"dataset": {"evidence_class": "public"}}, "evidence_not_independent"),
        ({"dataset": {"exposed_to_author": True}}, "evidence_exposed"),
        ({"dataset": {"exposed_to_fix": None}}, "evidence_exposed"),
        ({"dataset": {"shared_families": 2}}, "families_leaked"),
        ({"dataset": {"shared_families": None}}, "exposure_not_checked"),
        ({"integration": "mock"}, "evidence_is_mock"),
        ({"evaluator": None}, "evaluation_missing"),
        ({"evaluator": "Writer"}, "evaluation_not_independent"),
        ({"expires_at": NOW}, "evidence_expired"),
    ],
)
def test_weak_evidence_keeps_the_simple_route(over: Raw, code: str) -> None:
    both = imported(record(wins=except_research, **over), record(WORDS, **over))
    assert set(proposed(both).values()) == {BASE}
    assert code in why(both)
    assert both.report["control_problems"]
    assert "control_evidence_unusable" in why(both)


def test_a_control_cannot_be_evaluated_by_its_author() -> None:
    control = record(wins=except_research, author="outsider")
    made = imported(control, NEW)
    assert proposed(made)["research"] == BASE
    assert "evaluation_not_independent" in made.report["control_problems"]
    assert "control_evidence_unusable" in why(made)


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"arm": {"security_problems": None}}, "security_not_reviewed"),
        ({"arm": {"security_problems": ["prompt_injection"]}}, "prompt_injection"),
        ({"arm": {"cost_receipt_sha256": None}}, "cost_not_measured"),
        ({"arm": {"review": {}}}, "cost_not_measured"),
        ({"expires_at": NOW}, "evidence_expired"),
        ({"integration": "mock"}, "evidence_is_mock"),
        ({"rights": lambda _: ("use_not_allowed",)}, "use_not_allowed"),
        ({"rights": lambda s: ("revoked",) if s == limits_digest(LIMITS) else ()}, "limits_not_approved"),
        ({"limits": Limits(approval=None, most_cost_ratio_percent=200)}, "limits_not_approved"),
    ],
)
def test_what_only_a_person_can_state_is_never_assumed(over: Raw, code: str) -> None:
    made = imported(OLD, NEW, **over)
    assert set(proposed(made).values()) == {BASE}
    assert code in why(made)


@pytest.mark.parametrize(
    ("over", "gap"),
    [
        ({"registered_at": PAST}, "plan_after_results"),
        ({"seeds": (0, 1, 2, 3)}, "seeds_not_as_planned"),
        ({"evaluator": "stranger"}, "evaluator_not_as_planned"),
        ({"alpha_bps": 1}, "too_few_families"),
        ({"listed": cases(11)}, "tasks_not_as_planned"),
        ({"comparisons": (Comparison(name="x", control=H("x"), candidate=H(WORDS)),)}, "comparison_not_registered"),
    ],
)
def test_only_the_planned_comparison_counts(over: Raw, gap: str) -> None:
    made = imported(OLD, NEW, plans=plans((BASE, WORDS), **over))
    assert set(proposed(made).values()) == {BASE}
    assert f"research:{gap}" in made.report["arms"][WORDS]["gaps"]
    assert "not_measured" in why(made)


def test_an_unknown_part_never_becomes_a_smaller_number() -> None:
    def spent(case: Raw) -> Raw:
        return {**SPENT, "cost_microusd": None, "peak_memory_mb": None} if case["task_digest"] == lost else SPENT

    lost = next(c["task_digest"] for c in CASES if c["domain"] == "research")
    made = imported(OLD, record(WORDS, usage=spent))
    effort = made.candidates[1].effort
    assert (effort["research"].machine_microusd, effort["research"].peak_memory_mb) == (None, None)
    assert effort["exact_money"].machine_microusd == 7 * 36
    assert "research:machine_microusd_not_measured" in made.report["arms"][WORDS]["gaps"]
    assert proposed(made)["research"] == BASE


def test_failed_attempts_and_review_count_and_nothing_accepted_has_no_price() -> None:
    review = {d: {"microusd": 1000, "receipt_sha256": H("hours")} for d in DOMAINS}
    made = imported(OLD, NEW, arm={"review": review})
    # 36 runs of 7 each and the review, over 3 accepted runs of the one protected task.
    assert made.report["arms"][BASE]["domains"]["research"]["microusd_per_accepted_task"] == -(-(36 * 7 + 1000) // 3)
    none = imported(OLD, record(WORDS, wins=lambda c: c["domain"] != "refusal"))
    assert none.report["arms"][WORDS]["domains"]["refusal"]["microusd_per_accepted_task"] is None
    assert proposed(none)["research"] == BASE, "it harms refusals"


def test_a_limit_in_milliseconds_is_exact_at_its_edge() -> None:
    def at(most: int) -> tuple[str, ...]:
        limits = Limits(approval=H("owner"), most_cost_ratio_percent=200, most_ms_per_attempt=most)
        return why(imported(OLD, NEW, limits=limits))

    assert at(5) == ()
    assert at(4) == ("too_slow",)


def test_the_next_route_must_beat_the_one_that_would_be_in_place() -> None:
    made = imported(OLD, NEW, record(VECTORS))
    assert why(made, VECTORS) == ("no_proven_gain",), "it is as good as the simpler one that already won"
    assert made.candidates[2].results["research"].control == H(WORDS)
    assert made.candidates[2].results["refusal"].control == H(BASE)
    only_base = imported(OLD, NEW, record(VECTORS), plans=plans((BASE, WORDS), (BASE, VECTORS)))
    assert "research:comparison_not_registered" in only_base.report["arms"][VECTORS]["gaps"]


def test_arms_that_cannot_be_used_are_listed_and_not_dropped() -> None:
    def rejected(*records: Raw, stated: tuple[Raw, ...] | None = None) -> list[list[str]]:
        about = statement(*(stated or records))
        made = import_records(records, about, LIMITS, clean, decision_id="d1", now=NOW)
        assert set(proposed(made).values()) == {BASE}
        return [row["reasons"] for row in made.report["rejected"]]

    absent = [
        evidence.run(c["task_digest"], s, "unavailable", error="no_approved_weights") for c in CASES for s in SEEDS
    ]
    assert rejected(OLD, record(VECTORS, runs=absent)) == [["arm_unavailable"]]
    assert rejected(OLD, NEW, stated=(OLD,)) == [["not_in_statement"]]
    twin = record(WORDS, model={"manifest_digest": H("other")})
    assert rejected(OLD, NEW, twin) == [["approach_repeated"]] * 2
    assert rejected(OLD, record(WORDS, cases=cases(13))) == [["measured_on_other_tasks"]]
    refuses("baseline_missing_or_repeated", imported, NEW)


def test_the_same_runs_under_a_new_date_are_one_piece_of_evidence() -> None:
    later = record(WORDS, expires_at="2031-01-01T00:00:00Z")
    assert later["digest"] != NEW["digest"]
    for order in ((OLD, NEW, later), (later, NEW, OLD)):
        made = imported(*order)
        assert [row["reasons"] for row in made.report["rejected"]] == [["evidence_repeated"]]
        assert made.report["arms"][WORDS]["record"] == NEW["digest"], "the shorter life counts"


def test_statements_need_two_people_and_one_error_rate() -> None:
    with pytest.raises(ValidationError):
        statement(OLD, reviewer="Writer")
    with pytest.raises(ValidationError):
        statement(OLD, plans=plans((BASE, WORDS), alpha_bps=200))


def test_cheaper_steps_are_named_before_training() -> None:
    names = [c["task_digest"] for c in CASES if c["domain"] == "research"]

    def outcomes(case: Raw, seed: int) -> str:
        at = names.index(case["task_digest"]) if case["domain"] == "research" else 0
        return {1: "unavailable", 2: "passed" if seed else "failed"}.get(at, "failed" if at > 2 else "passed")

    def runs(rule: Callable[[Raw, int], str]) -> list[Raw]:
        return [
            evidence.run(c["task_digest"], s, rule(c, s), usage=SPENT, error=None if rule(c, s) == "passed" else "e")
            for c in CASES
            for s in SEEDS
        ]

    base = record(runs=runs(outcomes))
    helped = record(WORDS, wins=lambda c: c["task_digest"] not in names[8:], dataset={"evidence_class": "synthetic"})
    other = {**helped["dataset"], "evidence_class": "independent_holdout"}
    helped = reseal({**helped, "dataset": other})
    made = imported(base, helped, rights=lambda s: ("use_not_allowed",) if s == H(WORDS) else ())
    found = made.report["leads"]
    assert found["training"] == "disabled"
    assert found["domains"]["research"] == {
        "route": BASE,
        "tasks": {"passed": 1, "unavailable": 1, "unstable": 1, "unsolved": 4},
        "passed_by_other_route": {WORDS: 5},
        "next": "restore_service",
    }
    assert found["domains"]["refusal"]["next"] == "none"


def test_the_routers_that_exist_today_keep_the_simple_route() -> None:
    """The record that session A's own evaluation exports, on its published synthetic cases."""
    root = Path(__file__).parents[2] / "eval/routes"
    offered, asked = (json.loads((root / f"finance-{name}.json").read_bytes()) for name in ("catalogue", "cases"))
    old, new = (
        finance_eval.measured(
            router, approach, offered, asked, source_revision="0" * 40, measured_at=PAST, expires_at=FAR, seeds=SEEDS
        )
        for router, approach in (
            (RuleRouter(), BASE),
            (NearestRouter(HashedNgrams(), floor=150, margin=25), WORDS),
        )
    )
    made = import_records([old, new], statement(old, new), LIMITS, clean, decision_id="d1", now=NOW)
    assert set(proposed(made).values()) == {BASE}
    assert {"evidence_is_mock", "evidence_not_independent", "evidence_exposed", "evaluation_missing"} <= set(why(made))
    for domain, shown in made.report["arms"][WORDS]["domains"].items():
        assert shown["runs"] == new["summary"][domain]["runs"]
        assert shown["effort"]["machine_microusd"] is None, "nobody measured a cost"
    assert made.decision.integration is Integration.MOCK


# The ledger


def test_a_repeated_import_issues_no_second_decision(tmp_path: Path) -> None:
    path = tmp_path / "decisions.db"
    about = statement(OLD, NEW)

    def propose(*records: Raw, record: bool = True, **over: Any) -> Raw:
        with DecisionLedger(path, clock=lambda: NOW) as ledger:
            given = {"statement": about, "limits": LIMITS, "rights": clean, **over}
            shown = ledger.propose(
                records, given["statement"], given["limits"], given["rights"], actor="ann", record=record
            )
            ledger.verify_audit()
            return shown

    dry = propose(OLD, NEW, record=False)
    assert (dry["repeated"], dry["recorded"], dry["changes"]["research"]["previous"]) == (False, False, None)
    first = propose(OLD, NEW)
    assert (first["repeated"], first["decision"]) == (False, dry["decision"])
    again = propose(NEW, OLD)
    assert (again["repeated"], again["decision"]) == (True, first["decision"])
    assert again["changes"]["research"]["previous"] == WORDS

    lost = propose(OLD, NEW, rights=lambda s: ("rights_revoked",) if s == H(WORDS) else ())
    assert not lost["repeated"]
    assert lost["changes"]["research"]["proposed"] == BASE
    assert "rights_revoked" in lost["changes"]["research"]["kept_out"][WORDS]
    assert lost["decision"]["decision_id"] == "routing-2"


def test_withdrawn_evidence_never_returns() -> None:
    ledger = DecisionLedger(":memory:", clock=lambda: NOW)
    fresh = record(WORDS, expires_at="2031-01-01T00:00:00Z")

    def propose(new: Raw) -> Raw:
        return ledger.propose([OLD, new], statement(OLD, new), LIMITS, clean, actor="ann", record=True)

    assert propose(NEW)["changes"]["research"]["proposed"] == WORDS
    identity = read_record(NEW).identity
    assert ledger.withdraw(identity, actor="ann", reason="evaluator_error")
    assert not ledger.withdraw(identity, actor="ann", reason="evaluator_error")
    known = ledger.latest()
    assert known is not None
    assert known[1] == ["evidence_withdrawn"]
    for new in (NEW, fresh):
        shown = propose(new)["changes"]["research"]
        assert shown["proposed"] == BASE
        assert "evidence_withdrawn" in shown["kept_out"][WORDS]
    remeasured = record(WORDS, usage={**SPENT, "wall_ms": 6})
    assert propose(remeasured)["changes"]["research"]["proposed"] == WORDS, "a new measurement is new evidence"
    ledger.withdraw(read_record(OLD).identity, actor="ann", reason="evaluator_error")
    kept = propose(remeasured)["changes"]["research"]
    assert (kept["proposed"], kept["kept_out"][WORDS]) == (BASE, ["control_evidence_unusable"])


def test_the_command_is_a_dry_run_unless_told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setenv("GEFI_MODEL_STATE_DIR", str(tmp_path / "state"))
    # The synthetic measurements expire at FAR; exercise the real ledger at the fixture time.
    monkeypatch.setattr("gefi_model.adaptation.cli.DecisionLedger", partial(DecisionLedger, clock=lambda: NOW))
    files = {
        "old": OLD,
        "new": NEW,
        "statement": statement(OLD, NEW).to_wire(),
        "limits": LIMITS.model_dump(mode="json"),
        "problems": {H(BASE): [], H(WORDS): [], limits_digest(LIMITS): []},
    }
    for name, value in files.items():
        (tmp_path / name).write_text(json.dumps(value))
    line = ["routing-import", str(tmp_path / "old"), str(tmp_path / "new"), "--actor", "ann"]
    line += [f"--{name}={tmp_path / name}" for name in ("statement", "limits")]
    ledger = tmp_path / "state/adaptation/decisions.db"

    assert main(line) == 0
    unchecked = json.loads(capsys.readouterr().out)
    assert "rights_not_checked" in unchecked["changes"]["research"]["kept_out"][WORDS]
    assert not ledger.exists()
    line.append(f"--problems={tmp_path / 'problems'}")
    assert main([*line, "--record"]) == 0
    recorded = json.loads(capsys.readouterr().out)["changes"]
    assert recorded["refusal"]["proposed"] == BASE
    assert recorded["research"]["proposed"] == WORDS
    assert ledger.exists()
    assert main(["routing-withdraw", read_record(NEW).identity, "--actor", "ann", "--reason", "mistake"]) == 0
    assert json.loads(capsys.readouterr().out)["new"] is True
    assert main(line) == 0
    after = json.loads(capsys.readouterr().out)["changes"]["research"]
    assert (after["previous"], after["previous_problems"], after["proposed"]) == (WORDS, ["evidence_withdrawn"], BASE)


RESEALED: list[tuple[str, Callable[[], Raw]]] = [
    ("revision", lambda: record(WORDS, model={"source_revision": "1" * 40})),
    ("approach", lambda: record(VECTORS)),
    ("manifest", lambda: record(WORDS, model={"manifest_digest": H(VECTORS)})),
    ("dates", lambda: record(WORDS, expires_at="2031-01-01T00:00:00Z")),
    ("author", lambda: record(WORDS, author="someone")),
]


@pytest.mark.parametrize(("name", "again"), RESEALED)
@pytest.mark.parametrize("by", ["evidence", "record"])
def test_withdrawn_runs_do_not_return_under_another_label(name: str, again: Callable[[], Raw], by: str) -> None:
    """Issue #151."""
    ledger = DecisionLedger(":memory:", clock=lambda: NOW)
    ledger.propose([OLD, NEW], statement(OLD, NEW), LIMITS, clean, actor="ann", record=True)
    assert ledger.withdraw(
        read_record(NEW).identity if by == "evidence" else NEW["digest"], actor="ann", reason="error"
    )
    new = again()
    found = ledger.propose([OLD, new], statement(OLD, new), LIMITS, clean, actor="ann")["changes"]["research"]
    assert found["proposed"] == BASE, name
    assert "evidence_withdrawn" in found["kept_out"][new["model"]["approach"]]


def test_a_withdrawal_of_nothing_is_refused() -> None:
    ledger = DecisionLedger(":memory:", clock=lambda: NOW)
    refuses("evidence_unknown", ledger.withdraw, H("typing error"), actor="ann", reason="error")
    assert ledger.withdraw(read_record(NEW).identity, actor="ann", reason="error", unseen=True)
    assert not ledger.withdraw(read_record(NEW).identity, actor="ann", reason="error")
    ledger.verify_audit()


def test_an_approval_covers_only_the_limits_that_the_owner_saw() -> None:
    answers: dict[str, list[str]] = {H(BASE): [], H(WORDS): [], limits_digest(LIMITS): []}

    def owners(subject: str) -> list[str]:
        return answers.get(subject, ["rights_not_checked"])

    assert proposed(imported(OLD, NEW, rights=owners))["research"] == WORDS
    raised = LIMITS.model_copy(update={"most_cost_ratio_percent": 10_000})
    made = imported(OLD, NEW, limits=raised, rights=owners)
    assert proposed(made)["research"] == BASE
    assert why(made) == ("limits_not_approved",)
    assert made.report["limits"] == limits_digest(raised)


def test_nobody_reviews_their_own_route() -> None:
    made = imported(OLD, record(WORDS, author="Reviewer"))
    assert "reviewer_is_author" in why(made)
    assert proposed(made)["research"] == BASE
    own_base = imported(record(wins=except_research, author="Reviewer"), NEW)
    assert why(own_base) == ("control_evidence_unusable",)


def test_nothing_is_measured_in_the_future() -> None:
    later = plans((BASE, WORDS), registered_at="2027-01-01T00:00:00Z")
    old, new = (
        record(a, wins, measured_at="2028-01-01T00:00:00Z", expires_at="2029-01-01T00:00:00Z")
        for a, wins in ((BASE, except_research), (WORDS, lambda _: True))
    )
    refuses("baseline_missing_or_repeated", imported, old, new, plans=later)
    made = imported(OLD, new)
    assert made.report["rejected"][0]["reasons"] == ["measured_in_the_future"]


@pytest.mark.parametrize("table", ["decisions", "withdrawn"])
def test_a_ledger_notices_what_was_written_around_it(tmp_path: Path, table: str) -> None:
    path = tmp_path / "decisions.db"
    with DecisionLedger(path, clock=lambda: NOW) as ledger:
        ledger.propose([OLD, NEW], statement(OLD, NEW), LIMITS, clean, actor="ann", record=True)
        ledger.withdraw(NEW["digest"], actor="ann", reason="error")
        for verb in ("INSERT OR REPLACE", "INSERT OR IGNORE"):
            with pytest.raises(sqlite3.IntegrityError):
                ledger.db.execute(f"{verb} INTO {table} SELECT * FROM {table}")  # noqa: S608 - fixed names
        for change in (f"DELETE FROM {table}", f"UPDATE {table} SET at = 'x'"):  # noqa: S608 - fixed names
            with pytest.raises(sqlite3.IntegrityError):
                ledger.db.execute(change)
    DecisionLedger(path).close()
    with sqlite3.connect(path) as raw:
        raw.execute(f"DROP TRIGGER {table}_no_update")
        raw.execute(f"UPDATE {table} SET at = 'x'")  # noqa: S608 - fixed names
    raw.close()
    refuses("rows_differ_from_audit", DecisionLedger, path)
