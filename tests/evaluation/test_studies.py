"""Which claim each study supports. The register here is invented; test_with_gefi.py reads the real one."""

from __future__ import annotations

import itertools
import json
import time
import tracemalloc
from copy import deepcopy
from datetime import date
from typing import Any

import pytest

from gefi_model.evaluation.canonical import EvalError, digest, sha256_hex
from gefi_model.evaluation.specialist import runway, studies
from gefi_model.evaluation.venture import runner
from gefi_model.evaluation.venture.compose import seal
from gefi_model.evaluation.venture.engines import MODELS

COMMIT = "c" * 40
PEOPLE = {"id": "invented-reviewer", "kind": "human"}
REVIEW_DAY = date(2026, 12, 27)


def sha(name: str) -> str:
    return sha256_hex(name.encode())


def version(name: str, relation: str = "admitted_version", closure: str = "complete", file: str = "") -> dict[str, Any]:
    file = file or f"{name}.json"
    return {"version": name, "file": file, "sha256": sha(file), "relation": relation, "importClosure": closure}


def study(name: str, protocol: str, status: str | None, experiment: str = "X", discovery: str = "attempts_read") -> Any:
    outcome = None if status is None else {"attempt": "a.json", "kind": "final", "recordedStatus": status}
    return {
        "studyId": name,
        "experimentId": experiment,
        "protocolFile": f"{protocol}.json",
        "protocolSha256": sha(protocol),
        "discovery": discovery,
        "outcome": outcome,
    }


def model(code: str, status: str | None, versions: list[Any], *held: Any, routed: tuple[str, ...] = ()) -> Any:
    state = f"experiment_{status}" if status else "no_admitted_evidence"
    experiment = {"protocolVersion": "v1", "protocolSha256": sha(f"protocol {code}"), "status": status}
    disagreements = [
        s for s in held if status is not None and s["outcome"] and s["outcome"]["recordedStatus"] != status
    ]
    return {
        "definitionId": f"model-{code.lower()}",
        "experimentId": code,
        "evidenceState": state,
        "experiment": experiment if status else None,
        "referenceStudies": [],
        "declaredVersions": versions,
        "registeredStudies": list(held),
        "disagreements": [
            {"studyId": s["studyId"], "direction": f"experiment_{status}_study_{s['outcome']['recordedStatus']}"}
            for s in disagreements
        ],
        "routedApiVersions": list(routed),
    }


def models() -> list[Any]:
    """The shapes of the audit: five opposite pairs in four models, one routed without evidence, one open closure."""
    return [
        model("GF-M31", "passed", [version(MODELS["GF-M31"]), version("other-1.0.0", "separate_producer")]),
        model("GF-M32", "passed", [version(MODELS["GF-M32"])]),
        model("GF-M38", "passed", [version(MODELS["GF-M38"], closure="incomplete")], routed=("runway-1_0_0",)),
        model("GF-M39", None, [version("fund-1.0.0", "no_registered_experiment")], routed=("fund-1_0_0",)),
        model(
            "GF-M49",
            "passed",
            [
                version("capital-1.0.0", file="a.json"),
                version("capital-1.0.0", "no_registered_experiment", file="b.json"),
            ],
            study("accuracy", "p-accuracy", "failed", "GF-M49-FA"),
        ),
        model(
            "GF-M64",
            "failed",
            [version("vol-1.0.0")],
            study("hedge", "p-hedge", "passed", "GF-M64-HEDGE"),
            study("holdout", "p-holdout", "passed", "GF-M64"),
            study("later", "p-later", None, "GF-M64", "results_unread"),
        ),
        model("GF-M80", "passed", [version("facts-1.1.0")], study("review", "p-review", "failed", "GF-M80")),
        model("GF-M92", "passed", [version("reserve-1.0.0")], study("intervals", "p-intervals", "failed", "GF-M92")),
    ]


def raw(rows: list[Any]) -> bytes:
    totals = {
        "studyOutcomeDisagreementPairs": sum(len(m["disagreements"]) for m in rows),
        "declaredVersions": sum(len(m["declaredVersions"]) for m in rows),
    }
    return json.dumps({"view": studies.VIEW, "totals": totals, "models": rows}).encode()


def read(rows: list[Any] | None = None, **more: Any) -> dict[str, Any]:
    return studies.read_register(raw(models() if rows is None else rows), commit=COMMIT, **more)


def refused(code: str, action: Any) -> None:
    with pytest.raises(EvalError) as error:
        action()
    assert error.value.code == code


# ---------------------------------------------------------------- two results


def made(state: str = "passed", name: str = "a", **key: Any) -> dict[str, Any]:
    whole = {part: f"{part}-1" for part in studies.KEY}
    return studies.result({"kind": "study", "name": name}, {**whole, **key}, state)


def test_only_the_same_question_can_agree_or_conflict() -> None:
    assert studies.classify(made(), made(name="b"))[0] == "comparable_agreement"
    assert studies.classify(made(), made("failed", "b"))[0] == "comparable_conflict"
    assert studies.classify(made(), made("inconclusive", "b"))[0] == "comparable_inconclusive"
    for part in studies.KEY:
        # The outcomes are opposite and the names are equal. Neither makes it a conflict.
        assert studies.classify(made(), made("failed", **{part: "other"}))[:2] == ("different_question", [part])
        # What is not stated is not equal, and it is not different either.
        assert studies.classify(made(), made("failed", **{part: None}))[::2] == ("unread", [part])  # type: ignore[arg-type]
    assert studies.classify(made(protocol="other"), made(cutoff=None))[0] == "different_question"
    for state in ("missing", "unread"):
        for other in ("passed", "failed"):
            assert studies.classify(made(state), made(other))[0] == state
    assert studies.classify(made("unread"), made("missing"))[0] == "missing"


def test_an_equivalence_needs_a_person_and_covers_the_protocol_alone() -> None:
    one, two = sha("one"), sha("two")
    review = {"protocols": [one, two], "by": PEOPLE, "basis": sha("review"), "reviewed_at": "2026-12-27"}
    same = studies.equivalences([review], as_of=REVIEW_DAY)
    a, b = made(protocol=one), made("failed", "b", protocol=two)
    assert studies.classify(a, b)[0] == "different_question"
    assert studies.classify(a, b, same)[0] == studies.classify(b, a, same)[0] == "comparable_conflict"
    assert studies.classify(a, made("failed", protocol=two, inputs="other"), same)[:2] == (
        "different_question",
        ["inputs"],
    )
    assert studies.classify(a, made("failed", protocol=sha("three")), same)[0] == "different_question"
    refused(
        "equivalence_not_by_a_person", lambda: studies.equivalences([{**review, "by": {"id": "x", "kind": "model"}}])
    )
    refused("equivalence_fields", lambda: studies.equivalences([{**review, "protocols": [one, one]}]))
    refused("equivalence_fields", lambda: studies.equivalences([{**review, "basis": "they have the same name"}]))
    refused("equivalence_as_of_required", lambda: studies.equivalences([review]))
    refused("equivalence_review_from_future", lambda: studies.equivalences([review], as_of=date(2026, 12, 26)))
    for bad_date in ("2026-02-31", "20261227", "2026-12-27T00:00:00Z", None):
        refused(
            "equivalence_review_date_invalid",
            lambda: studies.equivalences([{**review, "reviewed_at": bad_date}], as_of=REVIEW_DAY),  # noqa: B023
        )


# ---------------------------------------------------------------- the register


def test_new_product_disagreement_shapes_keep_both_recorded_outcomes() -> None:
    rows = [
        model("GF-M01", "passed", [], study("uncertain", "p-a", "inconclusive"), study("absent", "p-b", None)),
        model("GF-M02", "blocked", [], study("pending", "p-c", "incomplete")),
        model("GF-M03", "inconclusive", [], study("known", "p-d", "failed")),
    ]
    found = studies.report(read(rows))
    assert found["schema"] == studies.EXPANDED_REPORT
    cases = {item["direction"]: item for item in found["affected"]}
    assert set(cases) == {
        "experiment_passed_study_inconclusive",
        "experiment_blocked_study_incomplete",
        "experiment_inconclusive_study_failed",
    }
    held = cases["experiment_blocked_study_incomplete"]
    assert [item["recorded_status"] for item in held["results"]] == ["blocked", "incomplete"]
    assert held["class"] == "missing"
    assert all(item["state"] == "open" for item in cases.values())
    assert found["qualified"] is False


def test_the_five_pairs_appear_once_with_both_outcomes() -> None:
    found = studies.report(read())
    pairs = [(r["results"][0]["experiment_id"], r["results"][1]["name"]) for r in found["affected"]]
    assert sorted(pairs) == [
        ("GF-M49", "accuracy"),
        ("GF-M64", "hedge"),
        ("GF-M64", "holdout"),
        ("GF-M80", "review"),
        ("GF-M92", "intervals"),
    ]
    assert len({r["claim"] for r in found["affected"]}) == 5
    for row in found["affected"]:
        assert (row["class"], row["state"]) == ("different_question", "open")
        assert row["differs"] == ["protocol"]
        assert {x["outcome"] for x in row["results"]} == {"passed", "failed"}
        assert {x["scope"] for x in row["results"]} == {"its_own_protocol_only"}
        assert {"protocols", "equivalence", "version", "limit"} <= {q["id"] for q in row["questions"]}
    names = {r["definition"]: [q["id"] for q in r["questions"]] for r in found["affected"]}
    assert "version_name" in names["model-gf-m49"]
    assert "version_name" not in names["model-gf-m80"]
    assert (found["qualified"], found["adjudicated_here"]) == (False, False)
    # Six studies and seven experiments: M64 has six pairs, three of them with the unread study.
    assert found["all_pairs_of_one_model"] == {
        "comparable_agreement": 0,
        "comparable_conflict": 0,
        "different_question": 6,
        "missing": 0,
        "unread": 3,
    }


def test_a_route_is_no_admission_and_an_admission_is_no_closure() -> None:
    standing = {r["experiment_id"]: r for r in studies.report(read())["standing"]}
    assert standing["GF-M39"]["open"] == [
        "admission:no_admitted_evidence",
        "routed_without_admitted_evidence",
        "no_admitted_version",
    ]
    assert (standing["GF-M38"]["admission"], standing["GF-M38"]["open"]) == (
        "experiment_passed",
        ["dependencies:incomplete"],
    )
    assert standing["GF-M32"]["open"] == []
    assert standing["GF-M49"]["open"] == ["version_name_on_two_files"]


def test_the_order_of_the_register_changes_nothing_but_its_own_digest() -> None:
    first = studies.report(read())
    turned = [
        {**m, "registeredStudies": m["registeredStudies"][::-1], "declaredVersions": m["declaredVersions"][::-1]}
        for m in models()[::-1]
    ]
    second = studies.report(read(turned))
    assert first["source"] != second["source"]
    assert {k: v for k, v in first.items() if k not in ("source", "digest")} == {
        k: v for k, v in second.items() if k not in ("source", "digest")
    }


def test_one_name_with_two_protocols_is_two_results() -> None:
    rows = models()
    rows[5]["registeredStudies"].append(study("hedge", "p-hedge-2", "inconclusive", "GF-M64-HEDGE"))
    rows[5]["disagreements"].append({"studyId": "hedge", "direction": "experiment_failed_study_inconclusive"})
    held = [r for r in read(rows)["results"] if r["source"]["name"] == "hedge"]
    assert len(held) == len({r["id"] for r in held}) == 2
    assert studies.classify(*held)[0] == "different_question"


def test_results_that_nobody_can_read_are_no_results() -> None:
    rows = models()
    rows[6]["registeredStudies"][0]["outcome"] = None
    rows[6]["disagreements"] = []
    for discovery, state in (("results_unread", "unread"), ("no_results", "missing")):
        rows[6]["registeredStudies"][0]["discovery"] = discovery
        view = read(rows)
        assert [r["state"] for r in view["results"] if r["source"]["name"] == "review"] == [state]
        assert len(studies.report(view)["affected"]) == 4


def test_what_a_reader_took_from_a_protocol_makes_a_conflict_possible() -> None:
    rows = models()
    same = {"inputs": "i", "cutoff": "c", "target_vintage": "first", "metric": "m", "tolerance": "0"}
    own = f"facts-1.1.0@{sha('facts-1.1.0.json')}"
    stated = {sha("protocol GF-M80"): same, sha("p-review"): {**same, "version": own}}
    review = {
        "protocols": [sha("protocol GF-M80"), sha("p-review")],
        "by": PEOPLE,
        "basis": sha("review"),
        "reviewed_at": "2026-12-27",
    }

    def kind(reviews: list[Any], more: dict[str, Any]) -> tuple[str, list[str]]:
        report = studies.report(read(rows, stated=more), reviews, as_of=REVIEW_DAY)
        if reviews:
            assert report["equivalence_reviews"] == {"as_of": "2026-12-27", "digests": [digest(review)]}
        found = report["affected"]
        row = next(r for r in found if r["definition"] == "model-gf-m80")
        return row["class"], [q["id"] for q in row["questions"]]

    assert kind([], stated)[0] == "different_question"
    assert kind([review], {})[0] == "unread"
    assert kind([review], stated) == ("comparable_conflict", ["conflict", "limit"])
    wrong = {sha("protocol GF-M80"): {"version": "facts-9@x"}}
    refused("version_contradicts_register", lambda: read(rows, stated=wrong))
    refused("claim_key_fields", lambda: read(rows, stated={sha("p-review"): {"protocol": "x"}}))


@pytest.mark.parametrize(
    ("code", "change"),
    [
        ("definition_duplicate", lambda r: r.append({**r[0], "experimentId": "GF-M99"})),
        ("experiment_duplicate", lambda r: r.append({**r[0], "definitionId": "model-other"})),
        ("study_duplicate", lambda r: r[7]["registeredStudies"].append(r[7]["registeredStudies"][0])),
        ("declaration_duplicate", lambda r: r[0]["declaredVersions"].append(r[0]["declaredVersions"][0])),
        ("register_contradicts_itself", lambda r: r[7].update(disagreements=[])),
        (
            "register_contradicts_itself",
            lambda r: r[7]["registeredStudies"][0]["outcome"].update(recordedStatus="passed"),
        ),
        ("register_fields", lambda r: r[0].pop("experiment")),
        ("register_fields", lambda r: r[0]["declaredVersions"][0].pop("sha256")),
    ],
)
def test_a_register_that_cannot_be_trusted_gives_nothing(code: str, change: Any) -> None:
    rows = models()
    change(rows)
    refused(code, lambda: read(rows))


def test_an_unknown_register_or_commit_is_refused() -> None:
    refused("register_view_unknown", lambda: studies.read_register(b'{"view":"v2"}', commit=COMMIT))
    refused("register_commit", lambda: studies.read_register(raw(models()), commit="main"))
    short = json.loads(raw(models()))
    short["totals"]["declaredVersions"] += 1
    refused("register_contradicts_itself", lambda: studies.read_register(json.dumps(short).encode(), commit=COMMIT))


# ---------------------------------------------------------------- generations


def decided(claim: str, **more: Any) -> dict[str, Any]:
    record = {
        "claim": claim,
        "says": "study_limits_use",
        "by": PEOPLE,
        "basis": sha("minutes"),
        "decided_at": "2026-12-27",
    }
    return {**record, **more}


def test_a_decision_makes_a_new_generation_and_ends_the_old_advice() -> None:
    found = studies.report(read())
    first = studies.generation(found)
    kept = deepcopy(first)
    advice = studies.recommend(first, "GF-M49", "Use the schedule for open invoices only.")
    assert (studies.stands(advice, first), advice["decides"]) == (None, False)
    claim = first["claims"][0]["claim"]
    second = studies.generation(found, first, [decided(claim)])
    assert (first, second["number"], second["previous"]) == (kept, 2, first["digest"])
    assert [c["state"] for c in second["claims"]] == ["decided", *["open"] * 4]
    # The decision explains the pair. It removes neither outcome.
    assert [c["results"] for c in second["claims"]] == [c["results"] for c in first["claims"]]
    assert studies.stands(advice, second) == "evidence_generation_changed"
    assert studies.stands({**advice, "text": "Use it for everything."}, first) == "recommendation_altered"
    refused("generation_without_change", lambda: studies.generation(found, second, [decided(claim)]))
    refused("resolution_forgotten", lambda: studies.generation(found, second))


def test_a_withdrawn_source_reopens_what_rested_on_it() -> None:
    found = studies.report(read())
    row = found["affected"][0]
    first = studies.generation(found, None, [decided(row["claim"])])
    gone = studies.generation(found, first, [decided(row["claim"])], [sha("minutes")])
    assert gone["claims"][0]["state"] == "open"
    refused("withdrawal_forgotten", lambda: studies.generation(found, gone, [decided(row["claim"])]))
    for name in (row["results"][1]["protocol"], row["results"][0]["result"]):
        states = [c["state"] for c in studies.generation(found, first, [decided(row["claim"])], [name])["claims"]]
        assert states == ["source_withdrawn", *["open"] * 4]
    everything = studies.generation(found, first, [decided(row["claim"])], [found["source"]["sha256"]])
    assert {c["state"] for c in everything["claims"]} == {"source_withdrawn"}


def test_a_later_result_is_a_new_claim_and_an_old_decision_does_not_cover_it() -> None:
    rows = models()
    before = studies.report(read(rows))
    m80 = next(r for r in before["affected"] if r["definition"] == "model-gf-m80")
    rows[6].update(experiment={**rows[6]["experiment"], "status": "failed"}, evidenceState="experiment_failed")
    rows[6]["registeredStudies"][0]["outcome"]["recordedStatus"] = "passed"
    rows[6]["disagreements"][0]["direction"] = "experiment_failed_study_passed"
    after = studies.report(read(rows))
    first = studies.generation(before, None, [decided(m80["claim"])])
    refused("resolution_of_unknown_claim", lambda: studies.generation(after, first, [decided(m80["claim"])]))
    second = studies.generation(after, first)
    assert {c["state"] for c in second["claims"]} == {"open"}


def test_generations_and_decisions_are_checked() -> None:
    found = studies.report(read())
    claim = found["affected"][0]["claim"]
    refused("report_altered", lambda: studies.generation({**found, "affected": []}))
    first = studies.generation(found)
    refused("generation_altered", lambda: studies.generation(found, {**first, "claims": []}, [decided(claim)]))
    for code, record in (
        ("resolution_not_by_a_person", decided(claim, by={"id": "m", "kind": "model"})),
        ("resolution_fields", decided(claim, says="study_was_wrong")),
        ("resolution_fields", decided(claim, basis="we talked")),
    ):
        refused(code, lambda record=record: studies.generation(found, first, [record]))
    refused("resolution_duplicate", lambda: studies.generation(found, first, [decided(claim), decided(claim)]))


# ---------------------------------------------------------------- the pack of GF-M38


BASE = seal(runner.load_cases()["manifest"])
PLACE = BASE["workspace"]
ENGINE = runner.reference_engine()


def pack(rows: list[Any] | None = None, manifest: Any = BASE, commit: str = COMMIT) -> dict[str, Any]:
    return runway.assemble(manifest, ENGINE, read(rows), workspace=PLACE, engine_commit=commit)


def whole() -> list[Any]:
    rows = models()
    rows[2]["declaredVersions"][0]["importClosure"] = "complete"
    return rows


def test_a_complete_example_replays_and_qualifies_nothing() -> None:
    first = pack(whole())
    assert runway.replay(first, BASE, ENGINE, read(whole()), workspace=PLACE) == first
    assert digest(first) == digest(pack(whole()))
    records = [{"kind": k, "subject": first["digest"], "result": "accepted"} for k in runway.APPROVALS]
    # Everything a rehearsal can hold. It is still no product kernel, and nothing can run.
    assert runway.blockers(first, records) == ["engine:independent_reference", "real_execution:not_implemented"]
    assert (first["state"], first["deployment"], first["qualified"]) == ("disabled", "denied", False)
    parts = first["components"]
    assert {n: p["model_id"] for n, p in parts.items()} == {
        "startup": "GF-M31",
        "valuation": "GF-M32",
        "runway": "GF-M38",
    }
    for part in parts.values():
        assert part["version"] == f"{MODELS[part['model_id']]}@{sha(MODELS[part['model_id']] + '.json')}"
        assert part["timing"]["from"] == BASE["basis_date"]
        assert (part["currency"], part["minor_digits"]) == (BASE["currency"], BASE["minor_digits"])


def test_open_dependencies_and_missing_records_are_named() -> None:
    first = pack()
    missing = [f"{k}:missing" for k in runway.APPROVALS]
    expected = [
        "runway:dependencies_incomplete",
        "engine:independent_reference",
        *missing,
        "real_execution:not_implemented",
    ]
    assert runway.blockers(first) == expected
    other = [{"kind": "rights", "subject": pack(whole())["digest"], "result": "accepted"}]
    assert "rights:missing" in runway.blockers(first, other)
    both = [{"kind": "rights", "subject": first["digest"], "result": r} for r in ("accepted", "rejected")]
    assert "rights:rejected" in runway.blockers(first, both)
    refused("pack_altered", lambda: runway.blockers({**first, "authority": "product_kernel"}))


def test_one_cent_changes_the_answer_and_the_comparison() -> None:
    found = pack()["counterexample"]
    assert found["runway_output"] != pack()["components"]["runway"]["output"]
    changed = found["comparisons_that_change"]
    assert changed["startup.opening_cash = runway.opening_cash"] == ["reconciled", "unreconciled"]
    assert changed["startup.closing_cash = runway.closing_cash"] == ["reconciled", "unreconciled"]


def test_an_engine_that_rounds_the_cent_away_is_found() -> None:
    class Rounds:
        authority, digest = ENGINE.authority, ENGINE.digest

        def __call__(self, model: str, value: dict[str, Any]) -> dict[str, Any]:
            value = deepcopy(value)
            if model == "GF-M38":
                cash = value["cash"]
                cash["openingCashMinor"] = str(int(cash["openingCashMinor"]) // 100 * 100)
            return ENGINE(model, value)

    refused(
        "one_cent_not_seen",
        lambda: runway.assemble(BASE, Rounds(), read(), workspace=PLACE, engine_commit=COMMIT),
    )


@pytest.mark.parametrize(
    ("code", "change"),
    [
        ("component_missing", lambda r: r.pop(1)),
        ("component_version_mixed", lambda r: r[0]["declaredVersions"][0].update(version="startup-2.0.0")),
        ("component_version_missing", lambda r: r[1]["declaredVersions"][0].update(relation="separate_producer")),
        ("component_result_missing", lambda r: r[1].update(experiment=None)),
    ],
)
def test_a_missing_or_other_component_gives_no_pack(code: str, change: Any) -> None:
    rows = whole()
    change(rows)
    refused(code, lambda: pack(rows))


def test_a_component_that_failed_or_refused_is_no_evidence() -> None:
    rows = whole()
    rows[1] = model("GF-M32", "failed", rows[1]["declaredVersions"])
    assert runway.blockers(pack(rows))[0] == "valuation:experiment_failed"
    changed = runner.changed(BASE, [["nodes.0.input.openingCashMinor", "1.5"]])
    refused("component_refused", lambda: pack(whole(), changed))


def test_a_result_states_its_whole_key_and_a_known_outcome() -> None:
    key = dict.fromkeys(studies.KEY)
    source = {"kind": "study", "name": "a"}
    refused("study_state_unknown", lambda: studies.result(source, key, "approved"))
    refused("claim_key_fields", lambda: studies.result(source, {**key, "note": None}, "passed"))
    refused("claim_key_fields", lambda: studies.result(source, {**key, "metric": ""}, "passed"))


def test_code_and_register_of_two_releases_give_no_pack() -> None:
    refused("release_mixed", lambda: pack(commit="d" * 40))
    first = pack()
    refused("pack_does_not_replay", lambda: runway.replay(first, BASE, ENGINE, read(whole()), workspace=PLACE))


# ---------------------------------------------------------------- cost


def test_a_register_with_151_versions_is_quick() -> None:
    rows = [
        model(
            f"GF-X{i:03}",
            "passed",
            [version(f"x{i}-1.0.0")],
            study(f"s{i}", f"p{i}", ("failed", "passed")[i % 2], f"GF-X{i:03}"),
        )
        for i in range(151)
    ]
    text = raw(rows)
    began = time.perf_counter()
    first = studies.report(studies.read_register(text, commit=COMMIT))
    took = time.perf_counter() - began
    tracemalloc.start()
    assert studies.report(studies.read_register(text, commit=COMMIT)) == first
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert len(first["affected"]) == 76
    assert len(list(itertools.chain(first["standing"]))) == 151
    assert (took < 5, peak < 20_000_000) == (True, True)


def test_pilot_cannot_use_an_experiment_for_a_different_declaration() -> None:
    view = read(whole())
    experiment = next(r for r in view["results"] if r["source"]["experiment_id"] == "GF-M31")
    experiment["key"]["version"] = "startup-1.0.0@" + "0" * 64
    refused(
        "component_result_version_mismatch",
        lambda: runway.assemble(BASE, ENGINE, view, workspace=PLACE, engine_commit=COMMIT),
    )


def test_declaring_product_authority_is_insufficient() -> None:
    class ClaimsProductAuthority:
        authority, digest = "product_kernel", ENGINE.digest

        def __call__(self, model: str, value: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError("an unverified engine was called")

    refused(
        "product_engine_unverified",
        lambda: runway.assemble(BASE, ClaimsProductAuthority(), read(), workspace=PLACE, engine_commit=COMMIT),
    )
