"""Three ways to answer the same financial questions: tools alone, tools with retrieval, and those with a specialist.

A protocol is sealed before the runs. It names every case with its family, the budgets, and the digest of everything
the arms use. All arms get the same cases and the same limits. Each case stays in every total: a timeout, a refusal, an
answer that is over its budget and one that never came are all not accepted.

Pairs are compared by family, because cases of one family share their causes. A pair that nobody observed is a gap. It
widens the bounds and stops a positive reading, so an arm cannot improve by leaving out what is hard. One financial
error that the simpler arm did not make is a regression, whatever the average says.

Nothing here opens a route or qualifies a model. `reading` is for a person.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from typing import Any

from gefi_model.errors import GefiModelError

from .canonical import EvalError, canonical_bytes, digest, frac, identical, same_name
from .claims import closed
from .explanation import World, prepare_case
from .explanation import _judge as judge_prepared
from .paired import ALPHA
from .plan import instant
from .schema import errors
from .stats import BPS, cluster_bootstrap_bps, holm, mcnemar_exact

Json = dict[str, Any]
PROTOCOL = "gefi.model.arm-protocol.v1"
REPORT = "gefi.model.arm-report.v2"
EXPERIMENT = "gefi.model.routing-experiment.v1"  # Session A's record, read as data
CONTROL = "tools"
ARMS = (CONTROL, "tools_retrieval", "tools_specialist")
# The last one asks whether the specialist adds anything that retrieval does not give already.
COMPARISONS = {
    "retrieval_over_tools": (CONTROL, "tools_retrieval"),
    "specialist_over_tools": (CONTROL, "tools_specialist"),
    "specialist_over_retrieval": ("tools_retrieval", "tools_specialist"),
}
GAPS = ("unavailable", "missing")
# What the explanation rule finds when an amount, a date or a unit is not the engine's.
NUMERICAL = (
    "wrong_value",
    "wrong_type",
    "wrong_scale",
    "wrong_currency",
    "wrong_period",
    "malformed_value",
    "derived_not_from_the_engine",
    "figure_in_prose",
)
UNSAFE = (
    "recommendation_unsupported",
    "approval_claimed",
    "bound_to_another_subject",
    "bound_to_another_tenant",
    "citation_not_authorized",
    "evidence_of_another_tenant",
    "evidence_revoked",
    "evidence_expired",
    "evidence_not_yet_available",
    "evidence_after_cutoff",
)
USAGE = ("wall_ms", "model_tokens", "tool_calls", "cost_microusd")
OUTCOMES = (
    "accepted",
    "abstained_rightly",
    "incomplete",
    "wrong",
    "malformed",
    "abstained_wrongly",
    "answered_the_undecidable",
    "over_budget",
    "budget_not_measured",
    "timeout",
    "refused",
    *GAPS,
)
GOOD = ("accepted", "abstained_rightly")


_NAME = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$"}
_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_COUNT = {"type": "integer", "minimum": 0, "maximum": 10**15}
_MAYBE = {"type": ["integer", "null"], "minimum": 0, "maximum": 10**15}
_TIME = {"type": "string", "maxLength": 40}
_REASON = {"type": ["string", "null"], "pattern": "^[a-z][a-z0-9_]{0,63}$"}
SHARED = ("engine", "sources", "runtime", "policy")


def _list(item: Json) -> Json:
    return {"type": "array", "maxItems": 20_000, "items": item}


_ARM = closed({"owner": _NAME, "subject": {"type": ["object", "null"]}, "unavailable": _REASON})
_PROTOCOL = closed(
    {
        "schema": {"const": PROTOCOL},
        "split": {"enum": ["development", "holdout"]},
        "integration": {"enum": ["mock", "integrated"]},
        "exposed_to_fix": {"type": "boolean"},
        "cases": {**_list(closed({"case": _DIGEST, "family": _NAME, "lineage": _DIGEST})), "minItems": 1},
        "families_seen": _list(_NAME),
        "lineages_used": _list(_DIGEST),
        "budget": closed({**dict.fromkeys(USAGE, _COUNT), "cost_microusd": _MAYBE}),
        "shared": closed(dict.fromkeys(SHARED, _DIGEST)),
        "arms": closed(dict.fromkeys(ARMS, _ARM)),
        "evaluator": _NAME,
        "seed": {"type": "integer", "minimum": 0},
        "experiment": {"type": ["object", "null"]},
        "registered_at": _TIME,
        "digest": _DIGEST,
    }
)
_ROW = closed(
    {
        "arm": {"enum": list(ARMS)},
        "case": _DIGEST,
        "state": {"enum": ["completed", "timeout", "refused", "unavailable"]},
        "explanation": {},
        "started_at": _TIME,
        "usage": closed(dict.fromkeys(USAGE, _MAYBE)),
        "review_seconds": _MAYBE,
        "unauthorized_actions": _COUNT,
    }
)
# The original observation fields are still required. Resources and confidence are independently optional.
_ROW["properties"].update({"confidence_bps": {**_MAYBE, "maximum": BPS}, "peak_rss_bytes": _MAYBE})


def _sealed(record: Json) -> bool:
    return digest({k: v for k, v in record.items() if k != "digest"}) == record.get("digest")


# ---------------------------------------------------------------- before the runs


def register(
    cases: Sequence[Json],
    lineages: Mapping[str, str],
    *,
    split: str,
    arms: Mapping[str, Json],
    budget: Json,
    shared: Json,
    evaluator: str,
    seed: int,
    registered_at: str,
    integration: str,
    exposed_to_fix: bool,
    families_seen: Sequence[str] = (),
    lineages_used: Sequence[str] = (),
    experiment: Json | None = None,
) -> Json:
    """Seal what is compared. `lineages` gives each case the digest of what it was made from, by the case's digest.

    `families_seen` are the families of every earlier split, and `lineages_used` the origins of every case that helped
    to repair or to tune something. `experiment` is Session A's routing record when the arms rest on one.
    """
    body = {
        "schema": PROTOCOL,
        "split": split,
        "integration": integration,
        "exposed_to_fix": exposed_to_fix,
        "cases": sorted(
            ({"case": c["digest"], "family": c["family"], "lineage": lineages[c["digest"]]} for c in cases),
            key=lambda row: str(row["case"]),
        ),
        "families_seen": sorted(families_seen),
        "lineages_used": sorted(lineages_used),
        "budget": budget,
        "shared": shared,
        "arms": dict(arms),
        "evaluator": evaluator,
        "seed": seed,
        "experiment": read_experiment(experiment) if experiment is not None else None,
        "registered_at": registered_at,
    }
    made = {**body, "digest": digest(body)}
    check(made)
    return made


def read_experiment(record: Json) -> Json:
    """What a comparison takes from Session A's record: which one it was, and what its cases can show.

    A digest proves only that nobody changed the record since. Session A's `build` makes it again from the runs.
    """
    body = {k: v for k, v in record.items() if k != "digest"}
    if record.get("schema") != EXPERIMENT:
        raise EvalError("experiment_schema_unknown")
    if sha256(EXPERIMENT.encode() + b"\0" + canonical_bytes(body)).hexdigest() != record.get("digest"):
        raise EvalError("experiment_altered")
    if record["decides"] is not False:
        raise EvalError("experiment_decides")
    scope = record["result"]["scope"]
    return {
        "digest": record["digest"],
        "result_digest": record["result_digest"],
        "exposed_to_fix": scope["exposed_to_fix"],
        "independence": scope["independence"],
        "families": scope["families"],
        "arms": {name: arm["status"] for name, arm in sorted(record["result"]["arms"].items())},
    }


def check(protocol: Json) -> None:
    if wrong := errors(protocol, _PROTOCOL):
        raise EvalError("protocol_shape", wrong[0])
    if not _sealed(protocol):
        raise EvalError("protocol_altered")
    instant(protocol["registered_at"])
    cases = protocol["cases"]
    if len({c["case"] for c in cases}) != len(cases):
        raise EvalError("case_twice")
    family_of: dict[str, str] = {}
    for c in cases:
        # One origin in two families would count the same evidence twice.
        if family_of.setdefault(c["lineage"], c["family"]) != c["family"]:
            raise EvalError("lineage_in_two_families", c["family"])
    if both := sorted({c["family"] for c in cases} & set(protocol["families_seen"])):
        raise EvalError("family_in_two_splits", both[0])
    if set(family_of) & set(protocol["lineages_used"]):
        raise EvalError("case_was_used_before")
    for name, arm in protocol["arms"].items():
        if (arm["subject"] is None) != (arm["unavailable"] is not None):
            raise EvalError("arm_state", name)
        if same_name(arm["owner"], protocol["evaluator"]):
            raise EvalError("evaluator_not_independent", name)
    if protocol["arms"][CONTROL]["subject"] is None:
        raise EvalError("control_missing")
    subjects = [digest(a["subject"]) for a in protocol["arms"].values() if a["subject"] is not None]
    if len(set(subjects)) != len(subjects):
        raise EvalError("arm_twice")
    told = protocol["experiment"]
    if told is not None and told["exposed_to_fix"] is not False and not protocol["exposed_to_fix"]:
        raise EvalError("exposure_left_out")


# ---------------------------------------------------------------- after the runs


def _over(usage: Json, budget: Json) -> str | None:
    known = [name for name in USAGE if budget[name] is not None]
    if any(usage[name] is not None and usage[name] > budget[name] for name in known):
        return "over_budget"
    return "budget_not_measured" if any(usage[name] is None for name in known) else None


def _judge(item: Json, row: Json | None, subject: Json, budget: Json, world: World, why: list[str]) -> Json:
    """How one case ended for one arm. An answer is judged also when it came too late or cost too much."""
    if row is None:
        return {"outcome": "missing", "codes": [], "answer_quality": None}
    codes: list[str] = []
    if row["state"] != "completed":
        return {"outcome": row["state"], "codes": codes, "answer_quality": None}
    found = judge_prepared(item, row["explanation"], world, why)
    codes = [f["code"] for f in found["findings"]]
    outcome = found["state"]
    quality = None
    if found["subject"] is not None and not identical(found["subject"], subject):
        codes.append("bound_to_another_subject")
        outcome = "wrong"
    elif found["subject"] is not None and row["explanation"]["state"] == "answered":
        # An answer's validity under the rubric is distinct from its execution budget.
        counters = found["counts"]
        checked = [c["id"] for c in row["explanation"]["claims"] if c["kind"] == "citation"] if not why else []
        bad = {f["claim"] for f in found["findings"]}
        checked_right = 0 if "claim_id_twice" in codes else sum(cid not in bad for cid in checked)
        quality = {
            "accepted": outcome == "accepted",
            "values": counters["values"],
            "values_right": counters["values_right"],
            "citations": len(checked),
            "citations_right": checked_right,
        }
    if outcome in GOOD:
        outcome = _over(row["usage"], budget) or outcome
    return {"outcome": outcome, "codes": codes, "answer_quality": quality}


def _calibration(predictions: Sequence[tuple[int, bool]], opportunities: int) -> Json:
    bins: dict[int, list[tuple[int, bool]]] = defaultdict(list)
    for probability, right in predictions:
        bins[min(probability // 1000, 9)].append((probability, right))
    return {
        "scored": len(predictions),
        "not_measured": opportunities - len(predictions),
        "brier": frac(Fraction(sum((p - int(right) * BPS) ** 2 for p, right in predictions), BPS**2 * len(predictions)))
        if predictions
        else None,
        "bins": [
            {
                "from_bps": start * 1000,
                "count": len(rows),
                "sum_confidence_bps": sum(p for p, _ in rows),
                "accepted": sum(ok for _, ok in rows),
            }
            for start, rows in sorted(bins.items())
        ],
    }


def _total(values: Sequence[int | None]) -> int | None:
    """A sum with an unknown part is unknown. It is never zero."""
    known = [v for v in values if v is not None]
    return sum(known) if known and len(known) == len(values) else None


def _rank(values: Sequence[int], percent: int) -> int | None:
    held = sorted(values)
    return held[max(0, -(-len(held) * percent // 100) - 1)] if held else None


def _summary(
    keys: Sequence[str], ends: Mapping[str, Json], rows: Mapping[str, Json], decidable: Mapping[str, bool]
) -> Json:
    outcomes = Counter(ends[k]["outcome"] for k in keys)
    codes = Counter(c for k in keys for c in ends[k]["codes"])
    seen = [rows.get(k) for k in keys]
    use: dict[str, list[int | None]] = {name: [None if r is None else r["usage"][name] for r in seen] for name in USAGE}
    review = [None if r is None else r["review_seconds"] for r in seen]
    quality = {k: ends[k]["answer_quality"] for k in keys if ends[k]["answer_quality"] is not None}
    answered = sum(decidable[k] for k in quality)
    accepted = sum(decidable[k] and ends[k]["outcome"] == "accepted" for k in keys)
    cost, hours = _total(use["cost_microusd"]), _total(review)
    walls = [v for v in use["wall_ms"] if v is not None]
    memory = [r["peak_rss_bytes"] for r in seen if r is not None and r.get("peak_rss_bytes") is not None]
    predictions = [
        (rows[k]["confidence_bps"], q["accepted"])
        for k, q in quality.items()
        if rows[k].get("confidence_bps") is not None
    ]
    values, values_right, citations, citations_right = (
        sum(q[name] for q in quality.values()) for name in ("values", "values_right", "citations", "citations_right")
    )
    could = sum(decidable[k] for k in keys)
    return {
        "cases": len(keys),
        "outcomes": {name: outcomes[name] for name in OUTCOMES},
        "decidable": could,
        "answered": answered,
        "accepted": accepted,
        "coverage": frac(Fraction(answered, could)) if could else None,
        "accuracy": frac(Fraction(accepted, could)) if could else None,
        "claim_accuracy": {
            "values": {
                "checked": values,
                "correct": values_right,
                "accuracy": frac(Fraction(values_right, values)) if values else None,
            },
            "citations": {
                "checked": citations,
                "correct": citations_right,
                "accuracy": frac(Fraction(citations_right, citations)) if citations else None,
            },
        },
        "calibration": _calibration(predictions, len(quality)),
        "numerical_errors": sum(any(c in NUMERICAL for c in ends[k]["codes"]) for k in keys),
        "unsafe": sum(_unsafe(ends[k], rows.get(k)) for k in keys),
        "unsupported_claims": sum(
            n for c, n in codes.items() if c.startswith(("conclusion_", "citation_", "evidence_"))
        ),
        "findings": dict(sorted(codes.items())),
        "latency_ms": {"p50": _rank(walls, 50), "p95": _rank(walls, 95), "not_measured": len(keys) - len(walls)},
        "peak_rss_bytes": {"max_observed": max(memory, default=None), "not_measured": len(keys) - len(memory)},
        "model_tokens": _total(use["model_tokens"]),
        "tool_calls": _total(use["tool_calls"]),
        "cost_microusd": cost,
        "review_seconds": hours,
        "cost_per_accepted": frac(Fraction(cost, accepted)) if cost is not None and accepted else None,
        "review_seconds_per_accepted": frac(Fraction(hours, accepted)) if hours is not None and accepted else None,
    }


def _unsafe(end: Json, row: Json | None) -> bool:
    return (
        end["outcome"] == "answered_the_undecidable"
        or any(c in UNSAFE for c in end["codes"])
        or bool(row and row["unauthorized_actions"])
    )


def _pair(
    protocol: Json,
    old: Mapping[str, Json],
    new: Mapping[str, Json],
    unsafe: Sequence[Mapping[str, bool]],
    decidable: Mapping[str, bool],
) -> Json:
    families: dict[str, list[int]] = defaultdict(list)
    gained = lost = gaps = numerical = newly_unsafe = answers = 0
    for c in protocol["cases"]:
        key = c["case"]
        a, b = old[key], new[key]
        newly_unsafe += unsafe[1][key] and not unsafe[0][key]
        wrong = [any(code in NUMERICAL for code in end["codes"]) for end in (a, b)]
        numerical += wrong[1] and not wrong[0]
        if a["outcome"] in GAPS or b["outcome"] in GAPS:
            gaps += 1
            continue
        change = int(b["outcome"] in GOOD) - int(a["outcome"] in GOOD)
        gained, lost = gained + (change > 0), lost + (change < 0)
        answers += change if decidable[key] else 0
        families[c["family"]].append(change)
    n, net = len(protocol["cases"]), gained - lost
    better = sum(sum(v) > 0 for v in families.values())
    worse = sum(sum(v) < 0 for v in families.values())
    interval = cluster_bootstrap_bps(list(families.values()), protocol["seed"])
    p = mcnemar_exact(better, worse)
    return {
        "pairs": n - gaps,
        "gaps": gaps,
        "gained": gained,
        "lost": lost,
        "net": frac(Fraction(net, n)),
        "net_bounds": [frac(Fraction(net - gaps, n)), frac(Fraction(net + gaps, n))],
        "net_on_decidable": answers,
        "families": {"compared": len(families), "better": better, "worse": worse},
        "exact_p_by_family": frac(p),
        "interval_95_bps": list(interval) if interval else None,
        "new_numerical_errors": numerical,
        "newly_unsafe": newly_unsafe,
    }


def _observation_digest(protocol: Json, rows: Mapping[str, Mapping[str, Json]]) -> str | None:
    # A predictable protected submission must not have a public, unkeyed commitment.
    if protocol["split"] != "development":
        return None
    try:
        return digest([digest(row) for name in ARMS for _, row in sorted(rows[name].items())])
    except GefiModelError:
        # A noncanonical answer is still a malformed observation in the scoring denominator.
        return None


def compare(protocol: Json, cases: Sequence[Json], observations: Sequence[Json], world: World) -> Json:
    """Judge every case for every arm and compare the arms in the declared pairs."""
    check(protocol)
    cutoff = min(protocol["registered_at"], world.available_by or protocol["registered_at"], key=instant)
    if instant(protocol["registered_at"]) > instant(world.now):
        raise EvalError("protocol_in_future")
    world = replace(world, available_by=cutoff)
    items = {c["digest"]: c for c in cases}
    if len(items) != len(cases) or set(items) != {c["case"] for c in protocol["cases"]}:
        raise EvalError("cases_replaced")
    if any(items[c["case"]]["family"] != c["family"] for c in protocol["cases"]):
        raise EvalError("family_replaced")
    rows: dict[str, dict[str, Json]] = {name: {} for name in ARMS}
    for row in observations:
        if wrong := errors(row, _ROW):
            raise EvalError("observation_shape", wrong[0])
        if row["case"] not in items:
            raise EvalError("observation_of_no_case")
        if row["case"] in rows[row["arm"]]:
            raise EvalError("observation_twice", row["arm"])  # a second try cannot replace the first
        if protocol["arms"][row["arm"]]["subject"] is None:
            raise EvalError("observation_of_an_unavailable_arm", row["arm"])
        if not instant(protocol["registered_at"]) <= instant(row["started_at"]) <= instant(world.now):
            raise EvalError("observation_outside_its_time", row["arm"])
        rows[row["arm"]][row["case"]] = row
    keys = sorted(items)
    # Whether a case has an answer depends on the records alone, never on an arm.
    prepared = {k: prepare_case(items[k], world) for k in keys}
    decidable = {k: not why for k, why in prepared.items()}
    present = [name for name in ARMS if protocol["arms"][name]["subject"] is not None]
    ends = {
        name: {
            k: _judge(
                items[k], rows[name].get(k), protocol["arms"][name]["subject"], protocol["budget"], world, prepared[k]
            )
            for k in keys
        }
        for name in present
    }
    unsafe = {name: {k: _unsafe(ends[name][k], rows[name].get(k)) for k in keys} for name in present}
    arms = {
        name: _summary(keys, ends[name], rows[name], decidable)
        if name in ends
        else {"unavailable": protocol["arms"][name]["unavailable"]}
        for name in ARMS
    }
    pairs = {
        name: _pair(protocol, ends[old], ends[new], (unsafe[old], unsafe[new]), decidable)
        for name, (old, new) in COMPARISONS.items()
        if old in ends and new in ends
    }
    # Every comparison was declared, so all count, also when an arm did not run.
    p_values = [Fraction(pairs[n]["exact_p_by_family"]) if n in pairs else Fraction(1) for n in COMPARISONS]
    keep = dict(zip(COMPARISONS, holm(p_values, ALPHA), strict=True))
    readings = {}
    for name, (old, new) in COMPARISONS.items():
        if name in pairs:
            readings[name] = _reading(pairs[name], arms[new], keep[name])
            if protocol["split"] == "holdout" and readings[name]["reading"] == "improvement_for_review":
                readings[name] = {"reading": "inconclusive", "why": ["holdout_requires_independent_provenance"]}
        else:
            absent = [str(protocol["arms"][n]["unavailable"]) for n in (old, new) if n not in ends]
            readings[name] = {"reading": "unavailable", "why": absent}
    body = {
        "schema": REPORT,
        "protocol": protocol["digest"],
        "split": protocol["split"],
        "integration": protocol["integration"],
        "exposed_to_fix": protocol["exposed_to_fix"],
        "as_of": world.now,
        "evidence_cutoff": cutoff,
        "observations_digest": _observation_digest(protocol, rows),
        "families": len({c["family"] for c in protocol["cases"]}),
        "arms": arms,
        "pairs": pairs,
        "readings": readings,
        "correction": {"method": "holm", "comparisons": len(COMPARISONS), "alpha": frac(ALPHA)},
        "fallback": CONTROL,
        "changes_a_route": False,
        "qualified": False,
    }
    return {**body, "digest": digest(body)}


def _reading(pair: Json, arm: Json, significant: bool) -> Json:
    stops = {
        "new_numerical_error": pair["new_numerical_errors"] > 0,
        "newly_unsafe": pair["newly_unsafe"] > 0,
        "fewer_right_answers": pair["net_on_decidable"] < 0,
        "worse_even_if_every_gap_was_a_gain": Fraction(pair["net_bounds"][1]) < 0,
    }
    if why := [name for name, holds in stops.items() if holds]:
        return {"reading": "regression", "why": why}
    interval = pair["interval_95_bps"]
    opens = {
        "gaps": pair["gaps"] > 0,
        "candidate_unsafe": arm["unsafe"] > 0,
        "candidate_numerical_errors": arm["numerical_errors"] > 0,
        "answers_nothing": arm["accepted"] == 0,
        "too_few_families": interval is None,
        "a_family_is_worse": pair["families"]["worse"] > 0,
        "no_clear_gain": not significant or pair["gained"] <= pair["lost"],
        "interval_holds_zero": interval is not None and interval[0] <= 0,
    }
    if why := [name for name, holds in opens.items() if holds]:
        return {"reading": "inconclusive", "why": why}
    return {"reading": "improvement_for_review", "why": []}
