"""Specialist catalogue (issue #35). Every ID below `SYN-` is invented. None is a GeFi model."""

from __future__ import annotations

import random
import time
from typing import Any

import pytest
from knowledge_support import FAR, NOW, PAST, H, refuses

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.catalogue import (
    CLAIMED,
    COLUMNS,
    Authority,
    Catalogue,
    Checks,
    DatasetNeed,
    Engine,
    EvaluationNeed,
    Export,
    SourceClaim,
    SpecialistProfile,
    compile_catalogue,
    eligibility,
    identity_key,
    read_export,
    reconcile,
)


def cells(model_id: str, kind: str = "original", parent: str = "", **over: str) -> list[str]:
    values = {"version": "v1", "domain": "credit", "title": f"Title of {model_id}", "status": "active", **over}
    return [model_id, kind, parent, values["version"], values["domain"], values["title"], values["status"]]


def export(
    *rows: list[str], source: str = "product", authority: Authority = "product_export", complete: bool = True
) -> Export:
    return read_export([list(COLUMNS), *rows], source_id=source, revision="r1", authority=authority, complete=complete)


def synthetic() -> list[list[str]]:
    """A crosswalk with the claimed numbers. It tests the arithmetic and says nothing about real models."""
    rows = [cells(f"SYN-O{i}") for i in range(1, 93)]
    rows += [cells(f"SYN-P{i}", "proposal") for i in range(1, 169)]
    return rows + [cells(f"SYN-X{i}", "extension", f"SYN-O{i % 92 + 1}") for i in range(1, 141)]


def test_the_claimed_numbers_are_checked_and_not_assumed() -> None:
    whole = compile_catalogue([export(*synthetic())])
    result = reconcile(whole)
    assert result["claimed_total"] == 400
    assert result["established"]
    assert {k: v["found"] for k, v in result["kinds"].items()} == CLAIMED
    fewer = reconcile(compile_catalogue([export(*synthetic()[1:])]))
    assert fewer["kinds"]["original"] == {"claimed": 92, "found": 91, "difference": -1, "state": "drift"}
    assert not fewer["established"]


def test_without_a_complete_export_nothing_is_counted() -> None:
    """The present real state: seven IDs in public issues, and no register."""
    seen = export(cells("SYN-O1"), cells("SYN-O2"), source="issues", authority="public_issue", complete=True)
    for exports in ([], [seen], [export(cells("SYN-O1"), complete=False)]):
        result = reconcile(compile_catalogue(exports))
        assert {(k["found"], k["state"]) for k in result["kinds"].values()} == {(None, "unavailable")}
        assert not result["established"]
    assert reconcile(compile_catalogue([seen]))["seen_without_complete_export"] == 2


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (cells("SYN-1")[:-1], "width_mismatch"),
        (cells("SYN-1", title="=HYPERLINK(1)"), "formula_cell"),
        (cells(" "), "identity_missing"),
        (cells("SYN 1"), "identifier_invalid"),
        (cells("SYN-1", domain="two words"), "identifier_invalid"),
        (cells("SYN-1", "variant"), "kind_unknown"),
        (cells("SYN-1", status="qualified"), "status_unknown"),
        (cells("SYN-1", version="latest"), "version_ambiguous"),
        (cells("SYN-1", version="v1 or v2"), "version_ambiguous"),
        (cells("SYN-1", "extension"), "parent_missing"),
        (cells("SYN-1", "original", "SYN-2"), "parent_unexpected"),
    ],
)
def test_a_bad_row_is_staged_with_a_reason(row: list[str], reason: str) -> None:
    found = export(cells("SYN-9"), row)
    assert found.staged == ((3, reason),)
    assert len(found.rows) == 1


def test_a_table_with_another_column_is_refused_whole() -> None:
    """A label or a score must not travel with an identity."""
    table = [[*COLUMNS, "expected_answer"], [*cells("SYN-1"), "42"]]
    refuses(
        "catalogue_columns_unexpected",
        read_export,
        table,
        source_id="s",
        revision="r1",
        authority="product_export",
        complete=True,
    )


def problems(catalogue: Catalogue, model_id: str) -> list[str]:
    return catalogue.problems(model_id)


def test_identities_that_do_not_fit_are_reported() -> None:
    found = compile_catalogue(
        [
            export(
                cells("SYN-1"),
                cells("SYN-01"),
                cells("SYN-2"),
                cells("SYN-2"),
                cells("SYN-3"),
                cells("SYN-3", version="v2"),
                cells("SYN-4", status="withdrawn"),
                cells("SYN-5", "extension", "SYN-4"),
                cells("SYN-6", "extension", "SYN-404"),
                cells("SYN-7", "extension", "SYN-8"),
                cells("SYN-8", "extension", "SYN-7"),
                cells("SYN-9", "extension", "SYN-8"),
            )
        ]
    )
    assert problems(found, "SYN-1") == problems(found, "SYN-01") == ["identifier_collision"]
    assert problems(found, "SYN-2") == ["identity_repeated"]
    assert problems(found, "SYN-3") == ["identity_conflict_in_source", "sources_disagree_on_version"]
    assert problems(found, "SYN-5") == ["parent_withdrawn"]
    assert problems(found, "SYN-6") == ["parent_unresolved"]
    assert problems(found, "SYN-7")[0] == problems(found, "SYN-8")[0] == "extension_cycle"
    assert problems(found, "SYN-9") == ["parent_extension_cycle"]
    assert problems(found, "SYN-404") == ["model_unknown"]
    assert found.public()["problems"]["extension_cycle"] == 2


def test_sources_that_disagree_are_both_kept() -> None:
    product = export(cells("SYN-1"), cells("SYN-2", "extension", "SYN-1"))
    register = export(
        cells("SYN-1", "proposal", domain="rates"),
        cells("SYN-2", "extension", "SYN-3"),
        cells("SYN-3"),
        source="register",
        authority="research_register",
    )
    found = compile_catalogue([register, product])
    assert problems(found, "SYN-1") == ["sources_disagree_on_kind", "sources_disagree_on_domain"]
    assert found.entries["SYN-1"].row.authority == "product_export"
    assert len(found.entries["SYN-1"].claims) == 2
    assert "sources_disagree_on_parent" in problems(found, "SYN-2")
    assert problems(found, "SYN-3") == ["not_in_product_export"]
    assert reconcile(found)["kind_disputed"] == 1


def test_a_cycle_across_two_sources_is_found() -> None:
    one = export(cells("SYN-1", "extension", "SYN-2"), cells("SYN-2"))
    two = export(cells("SYN-2", "extension", "SYN-1"), source="register", authority="research_register")
    assert "extension_cycle" in problems(compile_catalogue([one, two]), "SYN-1")


def test_similar_records_become_proposals_and_stay_apart() -> None:
    found = compile_catalogue(
        [
            export(
                cells("SYN-1", title="Loss given default!"),
                cells("SYN-2", title="loss given DEFAULT"),
                cells("SYN-3", title="loss given default", domain="rates"),
            )
        ]
    )
    assert [p["members"] for p in found.duplicates] == [["SYN-1", "SYN-2"]]
    assert found.duplicates[0]["status"] == "awaiting_decision"
    assert len(found.entries) == 3


def test_order_does_not_matter_and_one_source_counts_once() -> None:
    rows = synthetic()
    shuffled = rows[:]
    random.Random(3).shuffle(shuffled)  # noqa: S311 - a fixed order for the test
    assert compile_catalogue([export(*rows)]).digest == compile_catalogue([export(*shuffled)]).digest
    refuses("source_repeated", compile_catalogue, [export(cells("SYN-1")), export(cells("SYN-1"))])


def test_public_form_has_counts_only() -> None:
    shown = str(compile_catalogue([export(cells("SYN-1", title="Private title"))]).public())
    assert "SYN-1" not in shown
    assert "Private" not in shown


def test_keys_show_lookalikes() -> None:
    assert identity_key("SYN-M038") == identity_key("syn_m38") == identity_key("SYN.M.38")
    assert identity_key("SYN-M38") != identity_key("SYN-M380")
    assert identity_key("SYN-0") == "syn-0"


# Eligibility

CLEAN = Checks(
    source=lambda *_: [], dataset=lambda *_: [], tools=frozenset({"ratio_reader"}), engines=frozenset({H("engine")})
)


def profile(catalogue: Catalogue, model_id: str = "SYN-1", **over: Any) -> SpecialistProfile:
    entry = catalogue.entries[model_id]
    fields: dict[str, Any] = {
        "model_id": model_id,
        "version": entry.row.version,
        "kind": entry.row.kind,
        "parent": entry.row.parent_id,
        "domain": entry.row.domain,
        "sources": tuple(
            SourceClaim(source_id=r.source_id, revision=r.revision, authority=r.authority, row_sha256=r.sha256)
            for r in entry.claims
        ),
        "scope": "Synthetic ratio",
        "limitations": ("Invented for a test",),
        "engine": Engine(name="ratio", version="1.0.0", digest=H("engine"), owner="product"),
        "datasets": (DatasetNeed(contract="syn.balance.v1", use="computation", point_in_time=True),),
        "input_contract": "syn.in.v1",
        "output_contract": "syn.out.v1",
        "tools": ("ratio_reader",),
        "evaluations": (
            EvaluationNeed(
                requirement="numeric",
                oracle="hand_worked_cases",
                receipt_digest=H("receipt"),
                evaluator="outsider",
                integration=Integration.INTEGRATED,
                expires_at=FAR,
                verdict="passed",
                binding_digest=H("binding"),
                profile_digests=(H("runtime profile"),),
            ),
        ),
        "author": "writer",
        "owner": "model-owner",
        "lifecycle": "specified",
        "integration": Integration.INTEGRATED,
    }
    return SpecialistProfile(**{**fields, **over})


ONE = compile_catalogue([export(cells("SYN-1"), cells("SYN-2"), cells("SYN-3", "extension", "SYN-1"))])


def verdict(over: dict[str, Any], checks: Checks = CLEAN) -> list[str]:
    result = eligibility(profile(ONE, **over), ONE, checks, now=NOW)
    assert (result.state == "disabled") == bool(result.problems)
    return list(result.problems)


def receipt(**over: Any) -> dict[str, Any]:
    fields = profile(ONE).evaluations[0].model_dump()
    return {"evaluations": (EvaluationNeed(**{**fields, **over}),)}


def test_a_complete_profile_may_be_used_under_supervision_only() -> None:
    result = eligibility(profile(ONE), ONE, CLEAN, now=NOW)
    assert (result.state, result.problems) == ("eligible_for_supervised_use", ())


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"lifecycle": "proposed"}, "lifecycle_proposed"),
        ({"lifecycle": "withdrawn"}, "lifecycle_withdrawn"),
        ({"integration": Integration.MOCK}, "profile_is_mock"),
        ({"version": "v2"}, "profile_version_differs"),
        ({"domain": "rates"}, "profile_domain_differs"),
        ({"kind": "proposal"}, "profile_kind_differs"),
        ({"engine": None}, "engine_missing"),
        ({"engine": Engine(name="r", version="1", digest=H("other"), owner="p")}, "engine_not_registered"),
        ({"output_contract": None}, "contracts_missing"),
        ({"tools": ("shell",)}, "tool_not_registered"),
        ({"datasets": ()}, "datasets_not_stated"),
        ({"aliases": ("SYN-2",)}, "alias_is_another_model"),
        ({"evaluations": ()}, "evaluation_not_defined"),
        ({"evaluations": (EvaluationNeed(requirement="numeric", oracle="cases"),)}, "evaluation_missing"),
        (receipt(verdict=None), "evaluation_unbound"),
        (receipt(binding_digest=None), "evaluation_unbound"),
        (receipt(profile_digests=None), "evaluation_unbound"),
        (receipt(profile_digests=()), "evaluation_unbound"),
        (receipt(verdict="failed"), "evaluation_not_passed"),
        (receipt(verdict="inconclusive"), "evaluation_not_passed"),
        (receipt(evaluator="Writer"), "evaluation_not_independent"),
        (receipt(evaluator="MODEL-OWNER"), "evaluation_not_independent"),
        (receipt(integration=Integration.MOCK), "evaluation_is_mock"),
        (receipt(expires_at=NOW), "evaluation_expired"),
        ({"dependencies": ("SYN-2",)}, "dependency_unknown"),
        (
            {
                "sources": (
                    SourceClaim(source_id="product", revision="r0", authority="product_export", row_sha256=H(1)),
                )
            },
            "profile_cites_other_rows",
        ),
    ],
)
def test_each_missing_requirement_disables(over: dict[str, Any], problem: str) -> None:
    assert verdict(over) == [problem]


def test_a_missing_check_is_not_a_pass() -> None:
    assert set(verdict({}, Checks())) == {
        "source_check_unavailable",
        "dataset_check_unavailable",
        "engine_not_registered",
        "tool_not_registered",
    }


def test_withdrawal_of_a_parent_or_a_source_reaches_the_extension() -> None:
    lost = compile_catalogue([export(cells("SYN-1", status="withdrawn"), cells("SYN-3", "extension", "SYN-1"))])
    assert lost.affected("SYN-1") == ["SYN-1", "SYN-3"]
    assert eligibility(profile(lost, "SYN-3"), lost, CLEAN, now=NOW).problems == ("identity_parent_withdrawn",)
    revoked = Checks(lambda *_: ["source_revoked"], CLEAN.dataset, CLEAN.tools, CLEAN.engines)
    assert verdict({}, revoked) == ["source_revoked"]


def test_a_source_that_the_profile_does_not_cite_counts_too() -> None:
    register = export(cells("SYN-1"), source="register", authority="research_register")
    both = compile_catalogue([export(cells("SYN-1"), cells("SYN-3", "extension", "SYN-1")), register])
    only = tuple(s for s in profile(both).sources if s.source_id == "register")
    for gone, model_id, over in (("product", "SYN-1", {"sources": only}), ("register", "SYN-3", {})):
        stale = Checks(
            lambda source_id, _, gone=gone: ["source_stale"] if source_id == gone else [],  # type: ignore[misc]
            CLEAN.dataset,
            CLEAN.tools,
            CLEAN.engines,
        )
        assert eligibility(profile(both, model_id, **over), both, stale, now=NOW).problems == ("source_stale",)


def test_a_long_ancestry_is_a_problem_and_not_a_pass() -> None:
    rows = [cells("SYN-0", status="withdrawn")]
    rows += [cells(f"SYN-{i}", "extension", f"SYN-{i - 1}") for i in range(1, 40)]
    whole = compile_catalogue([export(*rows)])
    assert whole.problems("SYN-31") == ["parent_withdrawn"]
    assert whole.problems("SYN-39") == ["ancestry_too_long"]


def test_dependencies_are_followed_and_cycles_end() -> None:
    first, second = profile(ONE, dependencies=("SYN-2",)), profile(ONE, "SYN-2", lifecycle="withdrawn")
    known = {"SYN-1": first, "SYN-2": second}
    assert eligibility(first, ONE, CLEAN, now=NOW, profiles=known).problems == ("dependency_ineligible",)
    known["SYN-2"] = profile(ONE, "SYN-2", dependencies=("SYN-1",))
    assert eligibility(first, ONE, CLEAN, now=NOW, profiles=known).state == "disabled"
    known["SYN-2"] = profile(ONE, "SYN-2")
    assert eligibility(first, ONE, CLEAN, now=NOW, profiles=known).problems == ()


def test_a_profile_cannot_state_that_it_is_enabled() -> None:
    fields = profile(ONE).model_dump()
    with pytest.raises(ValueError, match="enabled"):
        SpecialistProfile(**{**fields, "enabled": True})
    with pytest.raises(ValueError, match="itself"):
        profile(ONE, dependencies=("SYN-1",))
    with pytest.raises(ValueError, match="parent"):
        profile(ONE, parent="SYN-2")
    with pytest.raises(ValueError, match="receipt"):
        EvaluationNeed(requirement="n", oracle="o", receipt_digest=H(1))
    with pytest.raises(ValueError, match="come with a receipt"):
        EvaluationNeed(requirement="n", oracle="o", verdict="passed")


def test_four_hundred_records_are_quick() -> None:
    assert PAST < NOW
    rows = synthetic()
    began = time.perf_counter()
    whole = compile_catalogue([export(*rows)])
    assert len(whole.entries) == 400
    assert time.perf_counter() - began < 5
