"""Reason codes in words for a person, and who can do something about each."""

from __future__ import annotations

import re

from gefi_model.marketplace.documents import Explanation, Resolver

_TEXTS: tuple[tuple[str, str, Resolver], ...] = (
    # The first pattern that matches the whole code counts.
    ("unknown_version_or_no_licence", "This project has no licence for such a version, or it does not exist.", "you"),
    ("licence_expired", "The licence of this project does not hold now.", "you"),
    ("licence_withdrawn", "The licence of this project was withdrawn.", "provider"),
    ("purpose_not_declared", "The version was not made for this purpose.", "nobody"),
    ("version_withdrawn", "The provider withdrew this version. It does not come back.", "nobody"),
    ("version_superseded", "A newer version took its place.", "you"),
    ("version_suspended", "The version is suspended while something is checked.", "provider"),
    ("catalogue_unavailable|catalogue_keeps_changing",
     "The catalogue gives no steady answer now. Try again.", "platform"),
    ("catalogue_dataset_not_admitted", "A dataset it needs is not admitted for this project and purpose.", "you"),
    ("catalogue_source_\\w+", "A source it rests on is revoked, too old or not admitted.", "provider"),
    ("catalogue_.*", "The catalogue has an open point about its identity, engine or data rights.", "provider"),
    ("thresholds_not_approved", "No owner has decided how good its results must be.", "owner"),
    ("release_not_authorized", "No owner has released this exact version.", "owner"),
    ("release_changed", "This version was released again since the run was recorded. Ask for a new run.", "you"),
    ("release_withdrawn", "The release of this version was withdrawn.", "nobody"),
    ("independent_review_open", "No independent person has accepted its evidence.", "reviewer"),
    ("specialist_not_named|\\w+_not_declared", "The release does not say what was checked.", "provider"),
    ("specialist_missing_.*", "Its financial results were never evaluated.", "evaluator"),
    ("\\w+_evidence_is_mock", "Its evidence comes from a rehearsal with invented parts.", "evaluator"),
    ("\\w+_benchmark_exposed", "Its author could have seen the questions it was tested on.", "evaluator"),
    ("\\w+_withdrawn_.*", "Evidence for it was withdrawn.", "evaluator"),
    ("\\w+_expired_.*", "Its evaluation is no longer valid.", "evaluator"),
    ("\\w+_awaiting_review_.*", "Its evaluation waits for an independent reviewer.", "reviewer"),
    ("\\w+_not_qualified_rejected_by_reviewer", "An independent reviewer rejected its evidence.", "provider"),
    ("\\w+_not_qualified_.*", "It did not meet a requirement of its evaluation.", "provider"),
    ("\\w+_(?:missing|refused)_.*|\\w+_receipt_names_another_owner",
     "Its evidence is missing or contradicts itself.", "evaluator"),
    ("description_missing", "The provider has not described this version.", "provider"),
    ("integration_is_mock", "This marketplace runs on invented parts. Nothing in it is available.", "platform"),
    ("runtime_\\w+", "No runtime serves this exact version now.", "platform"),
    ("appeal_point_not_open", "The appeal names a reason that the version does not have now.", "you"),
    ("appeal_id_reused", "This appeal ID belongs to another appeal.", "you"),
    ("listing_changed", "Something changed since the page was drawn. Look at the version again.", "you"),
    ("run_id_reused", "This run ID belongs to another request.", "you"),
    ("dataset_missing", "Choose a dataset for this input.", "you"),
    ("dataset_field_missing", "The dataset lacks a field that the version needs.", "you"),
    ("dataset_field_type", "A field of the dataset has another type.", "you"),
    ("dataset_field_unit", "A field of the dataset has another unit. It is not converted for you.", "you"),
    ("dataset_not_dated", "The input must be a dated view, and this dataset is not one.", "you"),
    ("dataset_too_old", "The dataset is older than the version allows.", "you"),
    ("dataset_from_the_future", "The dataset is dated later than now.", "you"),
    ("dataset_quality_open", "The quality checks of the dataset are not all accepted.", "you"),
    ("dataset_use_\\w+", "The data policy does not allow this use, or was not asked.", "you"),
    ("dataset_not_needed", "The version has no such input.", "you"),
    ("(?:first|second)_not_eligible", "One of the two versions is not available for this purpose.", "you"),
    ("evaluated_on_different_cases|different_\\w+", "The two were not judged on the same questions.", "evaluator"),
)  # fmt: skip


def explain(code: str) -> Explanation:
    """An unknown code still blocks and is shown as it is. It is never left out."""
    for pattern, text, who in _TEXTS:
        if re.fullmatch(pattern, code):
            return Explanation(code=code, text=text, resolved_by=who)
    return Explanation(code=code, text="A check that has no description yet did not pass.", resolved_by="platform")


__all__ = ["explain"]
