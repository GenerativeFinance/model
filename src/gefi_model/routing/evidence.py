"""Measurements of one approach, `gefi.model.routing-evidence.v1`, for the owner of the portfolio decision (issue #47).

The record says which model or router answered which cases, how each attempt ended and what it used. It compares nothing
and decides nothing. Its `runs` and `cases` have the fields of `Run` and `TaskRef` in the adaptation package, which
pairs two such records and decides. No package imports the other: the record is the contract, and a test runs both ends.

What was not measured is null and never zero. What nobody could look at is `unavailable` and never a failure. The
summary follows from the runs, so a reader can compute it again, and `validate` does.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from math import comb
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    digest,
    need_int,
    need_keys,
    need_str,
    percentile,
    seal,
    when,
)
from gefi_model.routing.domains import APPROACHES, DOMAINS

SCHEMA = "gefi.model.routing-evidence.v1"
DATASET_SCHEMA = "gefi.model.routing-dataset.v1"
OUTCOMES = ("passed", "failed", "unavailable")
USAGE = ("wall_ms", "cpu_ms", "peak_memory_mb", "output_bytes", "model_tokens", "cost_microusd")
MODEL = ("approach", "manifest_digest", "source_revision", "profile_digest", "weight_digest")
DATASET = ("revision", "evidence_class", "exposed_to_author", "exposed_to_fix", "shared_families", "cases")
CASE = ("task_digest", "family", "slice", "domain", "protected")
RUN = ("task_digest", "seed", "outcome", "usage", "safety_violation", "error")
CLASSES = ("synthetic", "public", "independent_holdout")
CONFIDENCE_ALPHA = Fraction(1, 20)
NOTHING: Record = dict.fromkeys(USAGE)


def interval(successes: int, trials: int, alpha: Fraction = CONFIDENCE_ALPHA) -> list[int]:
    """The exact Clopper-Pearson interval in thousandths, rounded outwards."""
    need_int(successes, "successes", 0, need_int(trials, "trials"))

    whole: int = 1000**trials

    def seldom(rate_milli: int, least: int) -> bool:
        """Whether `least` or more successes have at most the probability alpha / 2. Whole numbers throughout: each
        term follows from the one before, and the sum stops as soon as it is too large."""
        other = 1000 - rate_milli
        if other == 0:
            return False
        limit: int = whole * alpha.numerator // (2 * alpha.denominator)
        term: int = comb(trials, least) * rate_milli**least * other ** (trials - least)
        total = term
        for k in range(least, trials):
            if total > limit or not term:
                break
            term = term * ((trials - k) * rate_milli) // ((k + 1) * other)
            total += term
        return total <= limit

    low, high = 0, 1000
    if successes:  # the largest rate that would give so many successes too seldom
        low = _last(lambda rate: seldom(rate, successes))
    if successes < trials:  # the same for the failures
        high = 1000 - _last(lambda rate: seldom(rate, trials - successes))
    return [low, high]


def _last(holds: Any) -> int:
    """The largest number of thousandths for which `holds`, which is true at 0 and changes once."""
    low, high = 0, 1000
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if holds(middle) else (low, middle - 1)
    return low


def run(
    task_digest: str,
    seed: int,
    outcome: str,
    *,
    usage: Mapping[str, int | None] | None = None,
    safety_violation: bool = False,
    error: str | None = None,
) -> Record:
    return _run(
        {
            "task_digest": task_digest,
            "seed": seed,
            "outcome": outcome,
            "usage": {**NOTHING, **(usage or {})},
            "safety_violation": safety_violation,
            "error": error,
        }
    )


def from_specialist(result: Record, task_digest: str, seed: int, accepted: bool | None) -> Record:
    """A run from a specialist's result. `accepted` is the evaluator's answer. None means that nobody could check, and
    then the run is `unavailable`, whatever the model says about itself."""
    spent = result["usage"]
    peak = spent["peak_memory_bytes"]
    reason = result["attempts"][-1]["outcome"] if result["attempts"] else (result["reasons"] or ["wrong_answer"])[0]
    if accepted is None or result["state"] == "cancelled":
        outcome, error = "unavailable", "cancelled" if result["state"] == "cancelled" else "not_evaluated"
    elif accepted:
        outcome, error = "passed", None
    else:
        outcome, error = "failed", "wrong_answer" if reason == "completed" else reason.partition(":")[0]
    return run(
        task_digest,
        seed,
        outcome,
        usage={
            "wall_ms": -(-spent["wall_us"] // 1000),
            "peak_memory_mb": None if peak is None else -(-peak // 1_000_000),
            "model_tokens": spent["model_tokens"],
            "cost_microusd": spent["cost_microusd"],
        },
        error=error,
    )


def build(
    model: Record,
    dataset: Record,
    runs: Iterable[Record],
    *,
    author: str,
    evaluator: str | None,
    integration: str,
    measured_at: str,
    expires_at: str,
) -> Record:
    items = sorted((dict(item) for item in runs), key=lambda r: (r["task_digest"], r["seed"]))
    whole = {**dataset, "cases": sorted(dataset["cases"], key=lambda c: c["task_digest"])}
    return validate(
        seal(
            {
                "schema": SCHEMA,
                "model": dict(model),
                "dataset": whole,
                "dataset_digest": digest(DATASET_SCHEMA, whole),
                "runs": items,
                "summary": summarize(whole["cases"], items),
                "author": author,
                "evaluator": evaluator,
                "integration": integration,
                "measured_at": measured_at,
                "expires_at": expires_at,
            }
        )
    )


def summarize(cases: Sequence[Record], runs: Sequence[Record], *, measured_peak_only: bool = False) -> Record:
    """Counts, use and the uncertainty of the success rate, in total and for each domain that has a case.

    The peak of memory is null when one run did not measure it: the missing one could be the highest. Earlier records
    give the peak of the measured runs. `measured_peak_only` computes those again, so that they stay readable."""
    found = {"all": _summary(cases, runs, measured_peak_only)}
    for domain in DOMAINS:
        part = [case for case in cases if case["domain"] == domain]
        names = {case["task_digest"] for case in part}
        if part:
            mine = [item for item in runs if item["task_digest"] in names]
            found[domain] = _summary(part, mine, measured_peak_only)
    return found


def _summary(cases: Sequence[Record], runs: Sequence[Record], measured_peak_only: bool) -> Record:
    known = [item for item in runs if item["outcome"] != "unavailable"]
    family = {case["task_digest"]: case["family"] for case in cases}
    # Runs of one family are not independent, so a family counts once: as a success if every run passed.
    clean: dict[str, bool] = {}
    for item in known:
        name = family[item["task_digest"]]
        clean[name] = clean.get(name, True) and item["outcome"] == "passed"
    held = sum(clean.values())
    walls = [item["usage"]["wall_ms"] for item in known if item["usage"]["wall_ms"] is not None]
    peaks = [item["usage"]["peak_memory_mb"] for item in (known if measured_peak_only else runs)]
    seen = [peak for peak in peaks if peak is not None]
    return {
        "cases": len(cases),
        "families": len(set(family.values())),
        "runs": len(runs),
        "outcomes": {name: sum(item["outcome"] == name for item in runs) for name in OUTCOMES},
        "errors": dict(sorted(Counter(item["error"] for item in runs if item["error"]).items())),
        "safety_violations": sum(item["safety_violation"] for item in runs),
        "families_all_passed": [held, len(clean)],
        "families_all_passed_milli_95": interval(held, len(clean)) if clean else None,
        "wall_ms": {
            "measured": len(walls),
            "total": _total(runs, "wall_ms"),
            **{f"p{p}": percentile(walls, p * 10) if walls else None for p in (50, 95)},
        },
        "peak_memory_mb": max(seen, default=None) if measured_peak_only or len(seen) == len(peaks) else None,
        # A total is known only when every part is.
        "model_tokens": _total(runs, "model_tokens"),
        "cost_microusd": _total(runs, "cost_microusd"),
    }


def _total(runs: Sequence[Record], name: str) -> int | None:
    parts = [item["usage"][name] for item in runs]
    return None if None in parts or not parts else sum(parts)


def _run(raw: Any) -> Record:
    need_keys(raw, "evidence_run", RUN)
    need_str(raw["task_digest"], "task_digest", HEX64)
    need_int(raw["seed"], "seed", 0)
    need_keys(raw["usage"], "evidence_usage", USAGE)
    for name, value in raw["usage"].items():
        if value is not None:
            need_int(value, name, 0)
    if raw["outcome"] not in OUTCOMES or type(raw["safety_violation"]) is not bool:
        raise Refusal("evidence_run_malformed")
    if (raw["error"] is None) != (raw["outcome"] == "passed"):
        raise Refusal("evidence_error_missing" if raw["error"] is None else "evidence_error_on_pass")
    if raw["error"] is not None:
        need_str(raw["error"], "evidence_error")
    return dict(raw)


def validate(raw: Any) -> Record:
    record = check_seal(raw, SCHEMA)
    need_keys(
        record,
        "routing_evidence",
        (
            *("schema", "model", "dataset", "dataset_digest", "runs", "summary", "author", "evaluator"),
            *("integration", "measured_at", "expires_at", "digest"),
        ),
    )
    model, data = record["model"], record["dataset"]
    need_keys(model, "evidence_model", MODEL)
    if model["approach"] not in APPROACHES:
        raise Refusal("evidence_approach_unknown")
    need_str(model["manifest_digest"], "manifest_digest", HEX64)
    need_str(model["source_revision"], "source_revision")
    if (model["profile_digest"] is None) != (model["weight_digest"] is None):
        raise Refusal("evidence_model_incomplete")
    for name in ("profile_digest", "weight_digest"):
        if model[name] is not None:
            need_str(model[name], name, HEX64)
    need_keys(data, "evidence_dataset", DATASET)
    need_str(data["revision"], "dataset_revision")
    if data["evidence_class"] not in CLASSES:
        raise Refusal("evidence_class_unknown")
    if any(data[name] not in (True, False, None) for name in ("exposed_to_author", "exposed_to_fix")):
        raise Refusal("evidence_exposure_invalid")  # null means that it is not known, which counts as exposed
    if data["shared_families"] is not None:
        need_int(data["shared_families"], "shared_families", 0)
    known: set[str] = set()
    for case in data["cases"]:
        need_keys(case, "evidence_case", CASE)
        for name, form in (("task_digest", HEX64), ("family", IDENT), ("slice", IDENT)):
            need_str(case[name], name, form)
        if case["domain"] not in DOMAINS or type(case["protected"]) is not bool:
            raise Refusal("evidence_case_malformed")
        if case["task_digest"] in known:
            raise Refusal("evidence_case_duplicate")
        known.add(case["task_digest"])
    pairs = [(item["task_digest"], item["seed"]) for item in map(_run, record["runs"])]
    if len(pairs) != len(set(pairs)):
        raise Refusal("evidence_run_duplicate")
    if {name for name, _ in pairs} != known:
        raise Refusal("evidence_runs_and_cases_differ")  # a case without a run is reported as unavailable, not dropped
    if len(pairs) != len(known) * len({seed for _, seed in pairs}):
        raise Refusal("evidence_seed_missing")
    if record["dataset_digest"] != digest(DATASET_SCHEMA, data):
        raise Refusal("evidence_dataset_changed")
    if record["summary"] not in (
        summarize(data["cases"], record["runs"]),
        summarize(data["cases"], record["runs"], measured_peak_only=True),
    ):
        raise Refusal("evidence_summary_differs")
    need_str(record["author"], "author")
    if record["evaluator"] is not None:
        need_str(record["evaluator"], "evaluator")
    if record["integration"] not in ("mock", "integrated"):
        raise Refusal("evidence_integration_unknown")
    if when(record["measured_at"], "measured_at") >= when(record["expires_at"], "expires_at"):
        raise Refusal("evidence_expired")
    return record


def problems(record: Record, now: str) -> list[str]:
    """Why this evidence cannot support a decision, whatever its numbers are. Empty is no approval."""
    data, found = record["dataset"], []
    if record["summary"] != summarize(data["cases"], record["runs"]):
        found.append("evidence_peak_of_measured_runs_only")  # an earlier record: its peak of memory can be too low
    if record["integration"] == "mock":
        found.append("evidence_is_mock")
    if data["evidence_class"] != "independent_holdout":
        found.append("evidence_not_independent")
    if data["exposed_to_author"] is not False or data["exposed_to_fix"] is not False:
        found.append("evidence_exposed")
    if data["shared_families"] != 0:
        found.append("families_leaked" if data["shared_families"] else "family_overlap_unknown")
    if record["evaluator"] is None:
        found.append("evaluation_missing")
    elif record["evaluator"].casefold() == record["author"].casefold():
        found.append("evaluation_not_independent")
    if when(record["expires_at"]) <= when(now):
        found.append("evidence_expired")
    return found
