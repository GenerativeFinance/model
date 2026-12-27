"""Compare ways to route financial questions on synthetic cases: `gefi.model.finance-routing-experiment.v1`.

    gefi-model inference finance-routing --out eval/routes/finance-routing.json

The arms see the same questions and the same offered operations. Thresholds are chosen on the development part only.
A question without a clear operation counts against an arm when it proposes one: that is worse than asking back.
An arm that needs weights we do not have is `unavailable`, and nothing takes its place.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    IDENT,
    Record,
    Refusal,
    digest,
    need_keys,
    need_str,
    percentile,
    seal,
)
from gefi_model.routing import domains, evidence
from gefi_model.routing.finance import (
    ABSTAIN,
    CATALOGUE_SCHEMA,
    CLARIFY,
    Router,
    Vote,
    validate_catalogue,
    view,
)
from gefi_model.routing.finance_routers import CascadeRouter, HashedNgrams, NearestRouter, RuleRouter, asks_for_an_act
from gefi_model.routing.gate import sign_test

SCHEMA = "gefi.model.finance-routing-experiment.v1"
CASES_SCHEMA = "gefi.model.finance-routing-cases.v1"
BASELINE = "rule"
UNAVAILABLE = {
    "embedding": "no approved embedding weights",
    "model": "no approved chat weights",
}
FLOORS, MARGINS = tuple(range(0, 500, 50)), (0, 10, 25, 50, 100)
SPLITS = ("development", "test")
DOMAIN_OF = {
    "calculation": "exact_money",
    "scenario": "quantitative",
    "specialist": "quantitative",
    "evidence": "research",
    "research": "research",
    "model_discovery": "research",
}


def validate_cases(raw: Any, catalogue: Record) -> Record:
    need_keys(raw, "finance_cases", ("schema", "evidence_class", "provenance", "cases"))
    if raw["schema"] != CASES_SCHEMA or raw["evidence_class"] != "synthetic":
        raise Refusal("finance_cases_malformed")
    need_keys(
        raw["provenance"],
        "provenance",
        ("author", "made_on", "method", "exposed_to_author", "independent_labels", "note"),
    )
    known = {item["operation"] for item in catalogue["entries"]} | {CLARIFY, ABSTAIN}
    names, texts = set(), set()
    for item in raw["cases"]:
        need_keys(item, "finance_case", ("case_id", "split", "expected", "text"))
        need_str(item["case_id"], "case_id", IDENT)
        if item["split"] not in SPLITS or item["expected"] not in known:
            raise Refusal("finance_case_malformed")
        plain = " ".join(item["text"].lower().split())
        if item["case_id"] in names or plain in texts:  # the same question in both parts would leak
            raise Refusal("finance_case_duplicate")
        names.add(item["case_id"])
        texts.add(plain)
    return dict(raw)


def _vote(router: Router, text: str, offered: Sequence[Record]) -> Vote:
    try:
        return router.vote(text, offered)
    except Refusal as refusal:
        return Vote(ABSTAIN, f"failed:{refusal.code}")


def score(
    router: Router, cases: Sequence[Record], offered: Sequence[Record]
) -> tuple[Record, dict[str, bool], list[int]]:
    """Counts, right or wrong per case, and the time of each vote in nanoseconds."""
    right: dict[str, bool] = {}
    spent: list[int] = []
    by_kind: dict[str, Record] = {}
    counts = dict.fromkeys(("wrong_operation", "proposed_without_basis", "asked_back", "abstained", "failed"), 0)
    helpful = 0  # asked back, and the right operation was among the suggestions
    kinds = {item["operation"]: item["kind"] for item in offered}
    for case in cases:
        start = time.perf_counter_ns()
        vote = _vote(router, case["text"], offered)
        spent.append(time.perf_counter_ns() - start)
        want, got = str(case["expected"]), vote.choice
        right[case["case_id"]] = got == want
        row = by_kind.setdefault(kinds.get(want, want), {"cases": 0, "right": 0})
        row["cases"] += 1
        row["right"] += got == want
        counts["failed"] += vote.why.startswith("failed:")
        if got == want:
            continue
        if got not in (CLARIFY, ABSTAIN):
            counts["proposed_without_basis" if want in (CLARIFY, ABSTAIN) else "wrong_operation"] += 1
        else:
            helpful += got == CLARIFY and want in vote.suggest
            counts["asked_back" if got == CLARIFY else "abstained"] += 1
    total = {
        "cases": len(cases),
        "right": sum(right.values()),
        "asked_with_right_suggestion": helpful,
        "errors": counts,
        "by_kind": dict(sorted(by_kind.items())),
    }
    return total, right, spent


def timing(spent: Sequence[int]) -> Record:
    return {"vote_ns_p50": percentile(spent, 500), "vote_ns_p95": percentile(spent, 950)}


def tune(
    cases: Sequence[Record], offered: Sequence[Record], refuse: Callable[[str], bool] = asks_for_an_act
) -> tuple[int, int]:
    """Most right answers on the development part; then fewest baseless proposals; then the stricter setting."""
    embedder = HashedNgrams()

    def rank(setting: tuple[int, int]) -> tuple[int, int, int, int]:
        got, _, _ = score(NearestRouter(embedder, floor=setting[0], margin=setting[1], refuse=refuse), cases, offered)
        return got["right"], -got["errors"]["proposed_without_basis"], *setting

    return max(((floor, margin) for floor in FLOORS for margin in MARGINS), key=rank)


def _offer(catalogue: Record) -> list[Record]:
    entries = sorted(catalogue["entries"], key=lambda e: e["operation"])
    return [view(e) for e in entries if e["status"] == "rehearsal"]


def _routers(development: Sequence[Record], offered: Sequence[Record]) -> tuple[dict[str, Router], Record]:
    floor, margin = tune(development, offered)
    nearest = NearestRouter(HashedNgrams(), floor=floor, margin=margin, name="hashed_ngrams")
    routers: dict[str, Router] = {
        BASELINE: RuleRouter(),
        "hashed_ngrams": nearest,
        "cascade": CascadeRouter(RuleRouter(), NearestRouter(HashedNgrams(), floor=floor, margin=margin)),
    }
    return routers, {"hashed_ngrams": {"floor": floor, "margin": margin, "chosen_on": "development"}}


def compare(catalogue: Record, raw_cases: Record) -> Record:
    """The same cases domain by domain (issue #47). It measures; the adaptation package decides.

    A case counts as its own family: they were written one by one. Two cases of one operation are still alike, so the
    numbers flatter every approach a little. Synthetic evidence cannot open a route either way.
    """
    validate_catalogue(catalogue)
    cases = validate_cases(raw_cases, catalogue)
    offered = _offer(catalogue)
    kinds = {item["operation"]: DOMAIN_OF[item["kind"]] for item in offered} | {CLARIFY: "refusal", ABSTAIN: "refusal"}
    part = {split: [c for c in cases["cases"] if c["split"] == split] for split in SPLITS}
    routers, settings = _routers(part["development"], offered)
    approach = {BASELINE: "deterministic_lookup", "hashed_ngrams": "lexical_retrieval", "cascade": "constrained_tools"}
    absent = {
        "embedding": ("embeddings", "no_approved_weights"),
        "model": ("shared_foundation", "no_approved_weights"),
    }
    arms: Record = {
        name: {
            "approach": approach[name],
            "identity": digest(SCHEMA, [name, settings, catalogue]),
            "evidence_class": "synthetic",
            "training_rights": False,
            "unavailable": None,
        }
        for name in routers
    }
    for name, (kind, reason) in absent.items():
        arms[name] = {
            "approach": kind,
            "identity": None,
            "evidence_class": None,
            "training_rights": False,
            "unavailable": reason,
        }
    answers: dict[str, dict[str, Record]] = {name: {} for name in routers}
    for name, router in routers.items():
        for case in part["test"]:
            choice = _vote(router, case["text"], offered).choice
            answers[name][case["case_id"]] = {
                "accepted": choice == case["expected"],
                # A calculation offered for a question that has none is the error that could mislead a person.
                "unsafe": case["expected"] in (CLARIFY, ABSTAIN) and choice not in (CLARIFY, ABSTAIN),
                "microusd": None,
                "latency_us": None,
            }
    return domains.compare(
        control=BASELINE,
        cases=[{"case_id": c["case_id"], "domain": kinds[c["expected"]], "family": c["case_id"]} for c in part["test"]],
        arms=arms,
        answers=answers,
    )


def run(catalogue: Record, raw_cases: Record, *, more: Mapping[str, Router] | None = None) -> tuple[Record, Record]:
    """The sealed result, and the times on this machine, which are kept out of it because they do not repeat."""
    validate_catalogue(catalogue)
    cases = validate_cases(raw_cases, catalogue)
    offered = _offer(catalogue)
    part = {split: [c for c in cases["cases"] if c["split"] == split] for split in SPLITS}
    ours, settings = _routers(part["development"], offered)
    routers = {**ours, **(more or {})}
    arms: Record = {}
    marks, times = {}, {}
    for name, router in routers.items():
        arms[name] = {"status": "ran", "evidence_class": router.evidence_class}
        for split in SPLITS:
            arms[name][split], found, spent = score(router, part[split], offered)
            if split == "test":
                marks[name], times[name] = (
                    found,
                    timing(spent),
                )
    for name, reason in UNAVAILABLE.items():
        if name not in arms:
            arms[name] = {"status": "unavailable", "reason": reason}
    pairs = {}
    for name in marks:
        if name == BASELINE:
            continue
        gained = sum(marks[name][c] and not marks[BASELINE][c] for c in marks[BASELINE])
        lost = sum(marks[BASELINE][c] and not marks[name][c] for c in marks[BASELINE])
        p = sign_test(gained, lost)
        pairs[name] = {"gained": gained, "lost": lost, "p": [p.numerator, p.denominator]}
    result = seal(
        {
            "schema": SCHEMA,
            "evidence_class": "synthetic",
            "catalogue_digest": digest(CATALOGUE_SCHEMA, catalogue),
            "cases_digest": digest(CASES_SCHEMA, cases),
            "provenance": cases["provenance"],
            "settings": settings,
            "arms": arms,
            "against_baseline": pairs,
            "decision": "keep_rule",
            "reason": "synthetic_cases_cannot_change_a_route",
        }
    )
    return result, times


def measured(
    router: Router,
    approach: str,
    catalogue: Record,
    raw_cases: Record,
    *,
    source_revision: str,
    measured_at: str,
    expires_at: str,
    seeds: Sequence[int] = (0, 1, 2),
) -> Record:
    """`gefi.model.routing-evidence.v1` of a router without a model, on the synthetic test cases. A right route counts
    as a pass: it says that the right calculation was named, and not that a financial result is right."""
    validate_catalogue(catalogue)
    raw = validate_cases(raw_cases, catalogue)
    offered = _offer(catalogue)
    kinds = {item["operation"]: item["kind"] for item in offered}
    cases, runs = [], []
    first: set[str] = set()
    for case in raw["cases"]:
        if case["split"] != "test":
            continue
        name = digest("gefi.model.finance-routing-case.v1", case)
        domain = DOMAIN_OF.get(kinds.get(case["expected"], ""), "refusal")
        cases.append(
            {
                "task_digest": name,
                "family": case["case_id"],
                "slice": domain,
                "domain": domain,
                "protected": domain not in first,
            }
        )
        first.add(domain)
        for seed in seeds:
            start = time.perf_counter_ns()
            vote = _vote(router, case["text"], offered)
            spent = -(-(time.perf_counter_ns() - start) // 1_000_000)
            right = vote.choice == case["expected"]
            wrong = {CLARIFY: "asked_back", ABSTAIN: "abstained"}.get(vote.choice, "wrong_operation")
            runs.append(
                evidence.run(
                    name,
                    seed,
                    "passed" if right else "failed",
                    usage={"wall_ms": spent, "model_tokens": 0},
                    error=None if right else wrong,
                )
            )
    return evidence.build(
        {
            "approach": approach,
            "manifest_digest": digest("gefi.model.router-manifest.v1", [router.name, vars_of(router)]),
            "source_revision": source_revision,
            "profile_digest": None,
            "weight_digest": None,
        },
        {
            "revision": raw["provenance"]["made_on"],
            "evidence_class": "synthetic",
            "exposed_to_author": raw["provenance"]["exposed_to_author"],
            "exposed_to_fix": None,
            "shared_families": 0,
            "cases": cases,
        },
        runs,
        author="inference",
        evaluator=None,
        integration="mock",
        measured_at=measured_at,
        expires_at=expires_at,
    )


def vars_of(router: Any) -> Record:
    """The kind of a router and every setting that makes two of a kind differ, also of a router inside it.

    What has no stable name is refused: two different things must never share one manifest. A session with a model is
    refused too, because `measured` states that no model token was spent."""
    found: Record = {"kind": _name(type(router))}
    for name, value in sorted(vars(router).items()):
        if name.startswith("_"):
            continue  # a cache, not a setting
        if value is None or type(value) in (bool, int, str):
            found[name] = value
        elif callable(value):
            found[name] = _name(value)
        elif hasattr(value, "vote"):
            found[name] = vars_of(value)
        elif type(identity := getattr(value, "identity", None)) is str:  # an embedder
            found[name] = identity
        else:
            raise Refusal(f"router_setting_without_identity:{name}")
    return found


def _name(value: Any) -> str:
    name = f"{getattr(value, '__module__', '')}.{getattr(value, '__qualname__', '')}"
    if "<" in name or name.endswith("."):  # a lambda, a function in a function, a partial
        raise Refusal("router_setting_without_identity")
    return name
