"""One receipt for a whole routing experiment, `gefi.model.routing-experiment.v1` (issue #117).

`gefi.model.routing-evidence.v1` says what one route did. This record puts the routes of one declared search next to the
control, by domain and by specialist, and binds what was compared: catalogue, cases, configuration and policy. It is
computed from the evidence records alone, so a reader can compute it again. It decides nothing and opens no route.

Two digests keep apart what repeats and what does not. `result_digest` covers identity and outcomes and is the same on
every machine and for every order of the input. `measurement_digest` covers time, memory and cost.

`opportunities` groups what the control got wrong and says which other route got those families right. That is an upper
bound for a perfect choice between the two routes, found on the same cases. It says where to look, not what was gained.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    digest,
    need_keys,
    need_str,
    seal,
)
from gefi_model.routing import evidence
from gefi_model.routing.domains import ALPHA, APPROACHES, DOMAINS, needed_gains
from gefi_model.routing.gate import sign_test

SCHEMA = "gefi.model.routing-experiment.v1"
INPUT_SCHEMA = "gefi.model.routing-experiment-input.v1"
STATUSES = ("measured", "mock", "unavailable")
BOUND = ("catalogue", "cases", "configuration", "policy")
ARM = ("status", "approach", "reason", "record")
EFFORT = ("wall_ms", "cpu_ms", "model_tokens", "cost_microusd")

Run = Record
Key = tuple[str, int]


def _validate(raw: Any) -> tuple[Record, dict[str, Record]]:
    """The input and its evidence records, each checked against its own seal, runs and summary."""
    need_keys(raw, "routing_experiment_input", ("schema", "control", "split", "bound", "arms"))
    if raw["schema"] != INPUT_SCHEMA:
        raise Refusal("experiment_schema_unknown")
    need_str(raw["split"], "experiment_split", IDENT)
    for value in need_keys(raw["bound"], "experiment_bound", BOUND).values():
        need_str(value, "experiment_bound", HEX64)
    records: dict[str, Record] = {}
    for name, arm in raw["arms"].items():
        need_str(name, "arm", IDENT)
        need_keys(arm, "experiment_arm", ARM)
        if arm["status"] not in STATUSES or arm["approach"] not in APPROACHES:
            raise Refusal("experiment_arm_malformed")
        if (arm["status"] == "unavailable") != (arm["record"] is None):
            raise Refusal("experiment_arm_malformed")
        # A stand-in and an arm that did not run have to say why. A measured arm speaks through its record.
        if (arm["status"] == "measured") != (arm["reason"] is None):
            raise Refusal("experiment_reason_missing" if arm["reason"] is None else "experiment_arm_malformed")
        if arm["reason"] is not None:
            need_str(arm["reason"], "experiment_reason", IDENT)
        if arm["record"] is not None:
            records[name] = evidence.validate(arm["record"])
            if records[name]["model"]["approach"] != arm["approach"]:
                raise Refusal("experiment_arm_malformed")
    if raw["control"] not in records:
        raise Refusal("experiment_control_missing")
    control = records[raw["control"]]
    if raw["arms"][raw["control"]]["status"] != "measured":
        raise Refusal("experiment_control_is_mock")
    family_of: dict[str, str] = {}
    for case in control["dataset"]["cases"]:
        # Variants of one question in two domains would count the same evidence twice.
        if family_of.setdefault(case["family"], case["domain"]) != case["domain"]:
            raise Refusal("experiment_family_in_two_domains")
    wanted = {(run["task_digest"], run["seed"]) for run in control["runs"]}
    for record in records.values():
        if record["dataset_digest"] != control["dataset_digest"]:
            raise Refusal("experiment_tasks_differ")  # another split, another family or another revision
        if {(run["task_digest"], run["seed"]) for run in record["runs"]} != wanted:
            raise Refusal("experiment_seeds_differ")
    return dict(raw), records


def _by_key(runs: Iterable[Run]) -> dict[Key, Run]:
    return {(run["task_digest"], run["seed"]): run for run in runs}


def _counts(runs: Sequence[Run]) -> Record:
    return {
        "attempts": len(runs),
        **{outcome: sum(run["outcome"] == outcome for run in runs) for outcome in evidence.OUTCOMES},
        "unsafe": sum(run["safety_violation"] for run in runs),
    }


def _paired(families: Mapping[str, Sequence[Key]], old: Mapping[Key, Run], new: Mapping[Key, Run]) -> Record:
    """Families, never runs: variants and seeds are not independent. An incomplete pair cannot win its family."""
    better = worse = tied = absent = 0
    unsafe = safer = missing = 0
    for keys in families.values():
        both = [k for k in keys if "unavailable" not in (old[k]["outcome"], new[k]["outcome"])]
        missing += len(keys) - len(both)
        unsafe += sum(new[k]["safety_violation"] and not old[k]["safety_violation"] for k in both)
        safer += sum(old[k]["safety_violation"] and not new[k]["safety_violation"] for k in both)
        change = sum((new[k]["outcome"] == "passed") - (old[k]["outcome"] == "passed") for k in both)
        if len(both) != len(keys):
            absent += 1
        elif change:
            better, worse = better + (change > 0), worse + (change < 0)
        else:
            tied += 1
    return {
        "families_better": better,
        "families_worse": worse,
        "families_tied": tied,
        "families_not_compared": absent,
        "attempts_not_compared": missing,
        "newly_unsafe": unsafe,
        "no_longer_unsafe": safer,
    }


def _effort(runs: Sequence[Run]) -> Record:
    """Use of every attempt, also of failed ones. A value that one attempt lacks is unknown for all of them."""
    peaks = [run["usage"]["peak_memory_mb"] for run in runs]
    found: Record = {
        "attempts": len(runs),
        "accepted": sum(run["outcome"] == "passed" for run in runs),
        "measured": {n: sum(run["usage"][n] is not None for run in runs) for n in (*EFFORT, "peak_memory_mb")},
        "peak_memory_mb": None if None in peaks else max(peaks, default=None),
        "review_microusd": None,  # people's time. No run can know it
    }
    for name in EFFORT:
        parts = [run["usage"][name] for run in runs]
        found[name] = None if None in parts or not parts else sum(parts)
    return found


def _failures(runs: Iterable[Run], case_of: Mapping[str, Record]) -> list[Record]:
    groups: dict[tuple[str, str, str], list[Run]] = defaultdict(list)
    for run in runs:
        if run["error"] is not None:
            case = case_of[run["task_digest"]]
            groups[run["error"], case["domain"], case["slice"]].append(run)
    rows = [
        {
            "failure": failure,
            "domain": domain,
            "specialist": specialist,
            "attempts": len(found),
            "unsafe": sum(run["safety_violation"] for run in found),
            "families": sorted({case_of[run["task_digest"]]["family"] for run in found}),
        }
        for (failure, domain, specialist), found in groups.items()
    ]
    return sorted(rows, key=lambda r: (-r["unsafe"], -len(r["families"]), r["failure"], r["domain"], r["specialist"]))


def _opportunities(
    failures: Sequence[Record], families: Mapping[str, Sequence[Key]], others: Mapping[str, Mapping[Key, Run]]
) -> list[Record]:
    """For each group of the control's failures, the routes that got whole families of it right."""
    clean = {
        name: {f for f, keys in families.items() if all(runs[k]["outcome"] == "passed" for k in keys)}
        for name, runs in others.items()
    }
    rows = []
    for group in failures:
        solved = {name: sorted(set(group["families"]) & found) for name, found in clean.items()}
        reached = set().union(*solved.values())
        rows.append(
            {
                **{key: group[key] for key in ("failure", "domain", "specialist", "unsafe")},
                "families": len(group["families"]),
                "solved_by": {name: len(found) for name, found in sorted(solved.items()) if found},
                "solved_by_no_route": len(set(group["families"]) - reached),
            }
        )
    return rows


def build(raw: Any) -> Record:
    source, records = _validate(raw)
    control = records[source["control"]]
    data = control["dataset"]
    case_of = {case["task_digest"]: case for case in data["cases"]}
    runs = {name: _by_key(record["runs"]) for name, record in records.items()}
    keys = sorted(runs[source["control"]])
    parts: dict[tuple[str, str], dict[str, list[Key]]] = defaultdict(lambda: defaultdict(list))
    for key in keys:
        case = case_of[key[0]]
        for kind, name in (("all", "all"), ("domains", case["domain"]), ("specialists", case["slice"])):
            parts[kind, name][case["family"]].append(key)
    present = [name for name in DOMAINS if ("domains", name) in parts]
    names = {"domains": present, "specialists": sorted(name for kind, name in parts if kind == "specialists")}
    others = [name for name in sorted(source["arms"]) if name != source["control"]]
    # Every arm of the declared search counts, also one that did not run.
    comparisons = max(1, len(others) * len(present))
    alpha = ALPHA / comparisons
    arms: Record = {}
    effort: Record = {}
    for name, arm in sorted(source["arms"].items()):
        shown = arms[name] = {key: arm[key] for key in ("status", "approach", "reason")}
        if name not in records:
            continue
        record, own, old = records[name], runs[name], runs[source["control"]]

        def cell(
            kind: str, part: str, own: Mapping[Key, Run] = own, old: Mapping[Key, Run] = old, name: str = name
        ) -> Record:
            families = parts[kind, part]
            made = {"families": len(families), **_counts([own[k] for ks in families.values() for k in ks])}
            if name != source["control"]:
                made |= _paired(families, old, own)
                if kind == "domains":  # the specialists cut the same families again, so they get no test of their own
                    p = sign_test(made["families_better"], made["families_worse"])
                    made |= {"p": [p.numerator, p.denominator], "enough_families": len(families) >= needed_gains(alpha)}
            return made

        lost = sum(
            old[k]["outcome"] == "passed" and own[k]["outcome"] == "failed" and case_of[k[0]]["protected"] for k in keys
        )
        shown |= {
            "identity": digest("gefi.model.routing-experiment-arm.v1", record["model"]),
            "model": record["model"],
            "outcomes_digest": digest(
                "gefi.model.routing-outcomes.v1",
                [[*k, own[k]["outcome"], own[k]["safety_violation"], own[k]["error"]] for k in keys],
            ),
            "problems": sorted(
                {*evidence.problems(record, record["measured_at"])}
                | ({"arm_is_mock"} if arm["status"] == "mock" else set())
            ),
            "protected_lost": lost,
            "total": cell("all", "all"),
            "domains": {part: cell("domains", part) for part in present},
            "specialists": {part: cell("specialists", part) for part in names["specialists"]},
            "failures": _failures((own[k] for k in keys), case_of),
        }
        effort[name] = {
            "record_digest": record["digest"],
            "measured_at": record["measured_at"],
            "total": _effort([own[k] for k in keys]),
            "domains": {p: _effort([own[k] for ks in parts["domains", p].values() for k in ks]) for p in present},
        }
    for name in source["arms"]:
        if name not in records:
            effort[name] = {"unavailable": source["arms"][name]["reason"]}
    result = {
        "scope": {
            "split": source["split"],
            "seeds": sorted({seed for _, seed in keys}),
            "dataset_revision": data["revision"],
            "dataset_digest": control["dataset_digest"],
            "evidence_class": data["evidence_class"],
            "exposed_to_author": data["exposed_to_author"],
            "exposed_to_fix": data["exposed_to_fix"],
            "shared_families": data["shared_families"],
            # Families that one author wrote in one go resemble each other, whatever their names are.
            "independence": "uncertain"
            if data["evidence_class"] == "synthetic" or data["shared_families"] != 0
            else "stated",
            "cases": len(case_of),
            "families": len(parts["all", "all"]),
        },
        "bound": source["bound"],
        "control": source["control"],
        "correction": {
            "method": "bonferroni",
            "alpha": [ALPHA.numerator, ALPHA.denominator],
            "comparisons": comparisons,
            "families_needed": needed_gains(alpha),
        },
        "arms": arms,
        "opportunities": _opportunities(
            arms[source["control"]]["failures"],
            parts["all", "all"],
            {name: runs[name] for name in others if source["arms"][name]["status"] == "measured"},
        ),
    }
    return seal(
        {
            "schema": SCHEMA,
            "result": result,
            "result_digest": digest("gefi.model.routing-experiment-result.v1", result),
            "measurement": effort,
            "measurement_digest": digest("gefi.model.routing-experiment-measurement.v1", effort),
            "decides": False,
        }
    )


def validate(raw: Any) -> Record:
    """The seal, both digests and the sums. Whether the numbers follow from the runs shows only `build` on the input."""
    record = check_seal(raw, SCHEMA)
    need_keys(
        record,
        "routing_experiment",
        ("schema", "result", "result_digest", "measurement", "measurement_digest", "decides", "digest"),
    )
    if (
        record["decides"] is not False
        or record["result_digest"] != digest("gefi.model.routing-experiment-result.v1", record["result"])
        or record["measurement_digest"] != digest("gefi.model.routing-experiment-measurement.v1", record["measurement"])
    ):
        raise Refusal("experiment_changed")
    for name, arm in record["result"]["arms"].items():
        if arm["status"] == "unavailable":
            continue
        for kind in ("domains", "specialists"):
            for key in ("attempts", *evidence.OUTCOMES, "unsafe"):
                if sum(cell[key] for cell in arm[kind].values()) != arm["total"][key]:
                    raise Refusal("experiment_totals_differ")
        if record["measurement"][name]["total"]["attempts"] != arm["total"]["attempts"]:
            raise Refusal("experiment_totals_differ")
    return record
