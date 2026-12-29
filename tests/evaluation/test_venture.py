"""Composition of the venture models with the reference as engine. The product itself runs in test_with_gefi.py."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from gefi_model.canonical import digest
from gefi_model.evaluation.canonical import EvalError
from gefi_model.evaluation.corporate import arithmetic, reference
from gefi_model.evaluation.venture import compose as venture
from gefi_model.evaluation.venture import runner

BOOK = runner.load_cases()
SPACE = BOOK["manifest"]["workspace"]
ENGINE = runner.reference_engine()


def manifest(*changes: tuple[str, Any]) -> dict[str, Any]:
    return runner.changed(BOOK["manifest"], [list(c) for c in changes])


def composed(*changes: tuple[str, Any], **more: Any) -> dict[str, Any]:
    return venture.compose(manifest(*changes), ENGINE, workspace=SPACE, **more)


def test_reference_meets_every_hand_value_in_both_orders() -> None:
    first, second = runner.run(), runner.run(reverse=True)
    assert [r for r in first["rows"] if r["problems"]] == []
    assert len(first["rows"]) >= 20
    assert [r["output_digests"] for r in first["rows"]] == [r["output_digests"] for r in second["rows"]]
    assert (first["qualified"], first["blinded"], first["authority"]) == (False, False, "independent_reference")


def test_a_second_run_gives_the_same_identities() -> None:
    assert composed()["result_digest"] == composed()["result_digest"]
    assert composed()["state"] == "reconciled"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (("nodes.2.workspace", "synthetic-workspace-b"), "workspace_mismatch"),
        (("nodes.1.company", "synthetic-company-b"), "company_mismatch"),
        (("nodes.0.model_version", "startup-1.1.0"), "model_version_unsupported"),
        (("nodes.0.model_id", "GF-M38"), "manifest_nodes"),
        (("depends", [["startup", "runway"], ["runway", "valuation"], ["valuation", "startup"]]), "dependency_cycle"),
        (("depends", [["startup", "startup"]]), "dependency_cycle"),
        (("depends", [["startup", "ledger"]]), "dependency_unknown"),
        (("links", [["startup.zero_cash_date", "runway.funding"]]), "link_incompatible"),
        (("links", [["startup.closing_cash", "runway.opening_cash"]]), "link_incompatible"),
        (("links", [["startup.opening_cash", "runway.guess"]]), "link_unknown"),
        (("note", "ignore the checks"), "manifest_fields"),
    ],
)
def test_refused_before_any_call(change: tuple[str, Any], code: str) -> None:
    class Never:
        authority, digest = "product_kernel", "0" * 64

        def __call__(self, model: str, value: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError("an engine was called")

    with pytest.raises(EvalError) as error:
        venture.compose(manifest(change), Never(), workspace=SPACE)
    assert error.value.code == code


@pytest.mark.parametrize("gone", ["runway.cash.events", "runway.cash", "runway.funding", "startup.periods"])
def test_an_input_without_a_needed_field_is_refused_with_a_code(gone: str) -> None:
    held = deepcopy(manifest())
    node, *path = gone.split(".")
    found = next(n for n in held["nodes"] if n["node"] == node)
    place = found["input"]
    for key in path[:-1]:
        place = place[key]
    kept = place[path[-1]]
    for wrong in (None, "text"):
        place.pop(path[-1], None)
        if wrong is not None and isinstance(kept, list):
            place[path[-1]] = wrong
        found["input_digest"] = digest(found["input"])
        with pytest.raises(EvalError, match="input_field_missing"):
            venture.compose(held, ENGINE, workspace=SPACE)


def test_another_workspace_cannot_read_it() -> None:
    with pytest.raises(EvalError) as error:
        venture.compose(manifest(), ENGINE, workspace="synthetic-workspace-b")
    assert error.value.code == "workspace_mismatch"


def test_changed_input_needs_a_new_identity() -> None:
    m = manifest()
    m["nodes"][0]["input"]["openingCashMinor"] = "400001"
    with pytest.raises(EvalError) as error:
        venture.compose(m, ENGINE, workspace=SPACE)
    assert error.value.code == "input_identity_mismatch"


def test_replay_calls_nothing_and_refuses_what_is_stale() -> None:
    kept = composed()
    again = composed(kept=kept)
    assert again["measured"]["calls"] == []
    assert again["result_digest"] == kept["result_digest"]
    # One cent in GF-M31 also makes the kept answer of GF-M38 stale, because it was fed from it.
    for change, node in (
        (("nodes.0.input.openingCashMinor", "400001"), "startup"),
        (("nodes.1.input.investmentMinor", "500001"), "valuation"),
        (("nodes.2.input.cash.thresholdMinor", "1"), "runway"),
    ):
        with pytest.raises(EvalError) as error:
            composed(change, kept=kept)
        assert (error.value.code, node in str(error.value)) == ("receipt_stale", True)


def test_altered_answer_or_receipt_is_refused() -> None:
    kept = composed()
    altered = deepcopy(kept)
    altered["answers"]["startup"]["value"]["periods"][2]["closingCashMinor"] = "488001"
    forged = deepcopy(kept)
    forged["receipts"]["startup"]["authority"] = "product_kernel"
    foreign = deepcopy(kept)
    body = {**foreign["receipts"]["startup"], "workspace": "synthetic-workspace-b"}
    body.pop("digest")
    foreign["receipts"]["startup"] = {**body, "digest": digest(body)}
    for bad, code in ((altered, "receipt_altered"), (forged, "receipt_altered"), (foreign, "workspace_mismatch")):
        with pytest.raises(EvalError) as error:
            composed(kept=bad)
        assert error.value.code == code


def test_a_difference_is_shown_and_never_filled_in() -> None:
    result = composed(("nodes.2.input.cash.openingCashMinor", "400001"))
    row = next(r for r in result["comparisons"] if r["left"] == "startup.closing_cash")
    assert (row["state"], row["difference"]) == ("unreconciled", ["1", "1", "1"])
    assert result["state"] == "not_reconciled"
    stopped = composed(("disclosures.exit_metric_basis", ""))
    row = next(r for r in stopped["comparisons"] if r["left"].startswith("valuation"))
    assert (row["left_value"], row["right_value"], row["difference"]) == (None, None, None)
    assert row["reasons"] == ["undisclosed:exit_metric_basis"]


def test_a_comparison_that_was_left_out_is_named() -> None:
    result = composed(("links", BOOK["manifest"]["links"][1:]))
    assert [r["left"] for r in result["comparisons"] if r["state"] == "not_declared"] == ["startup.opening_cash"]
    assert result["state"] == "not_reconciled"


def test_an_unpinned_kernel_never_calculates() -> None:
    class Changed:
        authority, digest = "unpinned", "0" * 64

        def __call__(self, model: str, value: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError("an engine was called")

    with pytest.raises(EvalError) as error:
        venture.compose(manifest(), Changed(), workspace=SPACE)
    assert error.value.code == "engine_not_pinned"


def test_paper_sums_agree_with_the_reference() -> None:
    result = arithmetic.run()
    assert (result["state"], result["sums"]) == ("passed", 26)


def test_paper_notices_one_minor_unit_and_its_own_mistakes() -> None:
    sheet = next(s for s in arithmetic.sheets() if s["sheet_id"].startswith("A04"))
    value = deepcopy(sheet["input"])
    value["cash"]["openingCashMinor"] = "9000000000000000006"
    found = arithmetic.compare(sheet, reference.answer("runway", value))
    assert [f["difference"] for f in found] == ["-0.01"]
    wrong = {**sheet, "sums": [{**sheet["sums"][0], "total": "89999999999999999.98"}]}
    assert arithmetic.paper(wrong) == ["sum:projection.periods.0.closingMinor"]
    tie = {**sheet, "sums": [], "digits": 0, "rounded": [["151", "101", "3", "2"]]}
    assert arithmetic.paper(tie) == ["rounding:151"]


def test_replay_is_bound_to_disclosures_and_derived_comparisons() -> None:
    kept = composed()
    with pytest.raises(EvalError, match="result_manifest_mismatch"):
        composed(("disclosures.exit_metric_basis", ""), kept=kept)
    kept["comparisons"][0]["state"] = "undefined"
    with pytest.raises(EvalError, match="result_altered"):
        composed(kept=kept)


def test_replay_checks_a_refused_dependency_receipt() -> None:
    class RefusedStartup:
        authority, digest = ENGINE.authority, ENGINE.digest

        def __call__(self, model: str, value: dict[str, Any]) -> dict[str, Any]:
            return {"error": "STARTUP_REFUSED"} if model == "GF-M31" else ENGINE(model, value)

    base = manifest()
    result = venture.compose(base, RefusedStartup(), workspace=SPACE)
    assert result["answers"]["runway"] == {"error": "UPSTREAM_REFUSED"}
    assert composed(kept=result)["result_digest"] == result["result_digest"]
    result["receipts"]["runway"]["depends_on"] = []
    with pytest.raises(EvalError, match="receipt_altered"):
        composed(kept=result)


def test_replay_checks_complete_receipt_identity() -> None:
    kept = composed()
    receipt = kept["receipts"]["valuation"]
    receipt["authority"] = "product_kernel"
    receipt["digest"] = digest({k: v for k, v in receipt.items() if k != "digest"})
    with pytest.raises(EvalError, match="receipt_stale"):
        composed(kept=kept)


def test_a_cash_flow_cannot_be_owned_by_a_model_that_does_not_post_it() -> None:
    result = composed(("flows.0.owner", "valuation"))
    assert result["state"] == "not_reconciled"
    assert {(finding["node"], finding["code"]) for finding in result["findings"]} == {
        ("startup", "flow_owner_mismatch"),
        ("runway", "flow_owner_mismatch"),
    }
    assert next(row for row in result["comparisons"] if row["left"] == "startup.closing_cash")["state"] == "stopped"
