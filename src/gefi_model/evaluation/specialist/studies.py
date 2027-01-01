"""What each result of a study supports, when other results about the same model say something else.

An experiment and a study may carry the name of one model and ask different questions. A passed result is evidence for
its own question and for nothing else. So a result has a claim key, and two results are compared only when every part of
their keys is the same, or when a reviewer said that two protocols are equivalent. No outcome replaces another one here:
both stay in the report, and a person decides what they mean.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from ..canonical import EvalError, digest, sha256_hex, strict_loads

Json = dict[str, Any]
VIEW = "model-evidence-register-v1"
REPORT, GENERATION = "gefi.model.study-report.v1", "gefi.model.study-generation.v1"
EXPANDED_REPORT = "gefi.model.study-report.v2"
KEY = ("definition", "version", "protocol", "inputs", "cutoff", "target_vintage", "metric", "tolerance")
"""`version` is the declaration's name with the digest of its file. One name may stand on two files."""
CLASSES = ("comparable_agreement", "comparable_conflict", "different_question", "missing", "unread")
OUTCOMES = ("passed", "failed", "inconclusive")
_SHA = re.compile(r"[0-9a-f]{64}")
_OPPOSITE = {"experiment_passed_study_failed", "experiment_failed_study_passed"}


# ---------------------------------------------------------------- one result


def result(source: Json, key: Mapping[str, str | None], state: str, **more: Any) -> Json:
    """`None` in a key is a part that the source does not state. It is never taken to be equal to anything."""
    if set(key) != set(KEY) or any(v is not None and (not isinstance(v, str) or not v) for v in key.values()):
        raise EvalError("claim_key_fields")
    if state not in (*OUTCOMES, "missing", "unread"):
        raise EvalError("study_state_unknown", str(state))
    out = {"source": source, "key": dict(key), "state": state, "scope": "its_own_protocol_only", **more}
    return {**out, "id": digest({"source": source, "key": out["key"]})}


def classify(a: Json, b: Json, equivalent: Collection[frozenset[str]] = ()) -> tuple[str, list[str], list[str]]:
    """The class of a pair, the parts that differ, and the parts that at least one side does not state."""
    differs, unstated = [], []
    for name in KEY:
        left, right = a["key"][name], b["key"][name]
        if left is None or right is None:
            unstated.append(name)
        elif left != right and not (name == "protocol" and frozenset((left, right)) in equivalent):
            differs.append(name)
    states = (a["state"], b["state"])
    if "missing" in states:
        return "missing", differs, unstated
    if "unread" in states:
        return "unread", differs, unstated
    if differs:
        return "different_question", differs, unstated
    if unstated:  # Nothing speaks against the comparison, and nobody has read that it is allowed.
        return "unread", differs, unstated
    if "inconclusive" in states:
        return "comparable_inconclusive", differs, unstated
    return ("comparable_agreement" if states[0] == states[1] else "comparable_conflict"), differs, unstated


def equivalences(reviews: Iterable[Json], *, as_of: date | None = None) -> set[frozenset[str]]:
    """Protocols that a person declared to ask the same question. A name that looks alike is no such review."""
    out = set()
    for review in reviews:
        if set(review) != {"protocols", "by", "basis", "reviewed_at"}:
            raise EvalError("equivalence_fields")
        protocols, by = review["protocols"], review["by"]
        if (
            not isinstance(protocols, list)
            or len(protocols) != 2
            or not all(isinstance(p, str) and _SHA.fullmatch(p) for p in (*protocols, review["basis"]))
            or protocols[0] == protocols[1]
        ):
            raise EvalError("equivalence_fields", "digests of two protocols and of the written review")
        if not isinstance(by, dict) or not isinstance(by.get("id"), str) or not by["id"].strip():
            raise EvalError("equivalence_fields", "a named reviewer is required")
        if by.get("kind") != "human":
            raise EvalError("equivalence_not_by_a_person")
        try:
            reviewed = date.fromisoformat(review["reviewed_at"])
            if reviewed.isoformat() != review["reviewed_at"]:
                raise ValueError
        except (TypeError, ValueError):
            raise EvalError("equivalence_review_date_invalid") from None
        if as_of is None:
            raise EvalError("equivalence_as_of_required")
        if reviewed > as_of:
            raise EvalError("equivalence_review_from_future")
        out.add(frozenset(protocols))
    return out


# ---------------------------------------------------------------- the product's register


def _once(names: Iterable[str], what: str) -> None:
    twice = sorted(n for n, count in Counter(names).items() if count > 1)
    if twice:
        raise EvalError(f"{what}_duplicate", ", ".join(twice[:5]))


def _version(row: Json) -> str:
    return f"{row['version']}@{row['sha256']}"


def _key(definition: str, protocol: str | None, version: str | None, stated: Mapping[str, Json]) -> Json:
    more = dict(stated.get(protocol or "", {}))
    if set(more) - (set(KEY) - {"definition", "protocol"}):
        raise EvalError("claim_key_fields", "a reader may add parts of the key, and not the model or the protocol")
    if version is not None and more.get("version", version) != version:
        raise EvalError("version_contradicts_register", definition)
    return {**dict.fromkeys(KEY), **more, "definition": definition, "protocol": protocol} | (
        {"version": version} if version is not None else {}
    )


def read_register(raw: bytes, *, commit: str, stated: Mapping[str, Json] | None = None) -> Json:
    """Every result in the product's register, one by one. `stated` maps the digest of a protocol to the parts of the
    key that a reader took from it. The register itself names only the model, the protocol and an admitted version."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise EvalError("register_commit")
    register = strict_loads(raw)
    if not isinstance(register, dict) or register.get("view") != VIEW:
        raise EvalError("register_view_unknown")
    stated = stated or {}
    results, models = [], {}
    try:
        rows = register["models"]
        _once((m["definitionId"] for m in rows), "definition")
        _once((m["experimentId"] for m in rows), "experiment")
        for m in sorted(rows, key=lambda m: m["definitionId"]):
            name, versions = m["definitionId"], m["declaredVersions"]
            _once((v["file"] for v in versions), "declaration")
            # One study name with two protocols is two results. The same protocol twice is one receipt counted twice.
            _once((f"{s['studyId']}/{s['protocolSha256']}" for s in m["registeredStudies"]), "study")
            _once((s["studyId"] for s in m["referenceStudies"]), "reference_study")
            admitted = [v for v in versions if v["relation"] == "admitted_version"]
            experiment, common = m["experiment"], {"definition": name, "experiment_id": m["experimentId"]}
            if experiment is not None:
                own = _version(admitted[0]) if len(admitted) == 1 else None
                source = {
                    "kind": "experiment",
                    **common,
                    "name": f"{m['experimentId']}/{experiment['protocolVersion']}",
                }
                state = experiment["status"] if experiment["status"] in OUTCOMES else "missing"
                results.append(
                    result(
                        source,
                        _key(name, experiment["protocolSha256"], own, stated),
                        state,
                        **_raw_status(experiment["status"]),
                    )
                )
            for study in m["registeredStudies"]:
                outcome = study["outcome"]
                recorded = outcome["recordedStatus"] if outcome is not None else None
                state = recorded if recorded in OUTCOMES else _absent(study)
                source = {"kind": "registered_study", **common, "name": study["studyId"]}
                source["experiment_id"] = study["experimentId"]
                results.append(
                    result(source, _key(name, study["protocolSha256"], None, stated), state, **_raw_status(recorded))
                )
            for study in m["referenceStudies"]:
                source = {"kind": "reference_study", **common, "name": study["studyId"]}
                results.append(result(source, _key(name, None, None, stated), study["status"]))
            models[name] = {
                "experiment_id": m["experimentId"],
                "admission": m["evidenceState"],
                "routed": sorted(m["routedApiVersions"]),
                "versions": {
                    _version(v): {"relation": v["relation"], "dependencies": v["importClosure"]} for v in versions
                },
                "names_on_two_files": sorted(n for n, c in Counter(v["version"] for v in versions).items() if c > 1),
            }
        claimed = sorted((m["definitionId"], d["studyId"], d["direction"]) for m in rows for d in m["disagreements"])
        totals = (register["totals"]["studyOutcomeDisagreementPairs"], register["totals"]["declaredVersions"])
    except (KeyError, TypeError, IndexError) as error:
        raise EvalError("register_fields", repr(error)) from None
    _once((r["id"] for r in results), "receipt")
    out = {
        "source": {"commit": commit, "sha256": sha256_hex(raw), "view": VIEW},
        "results": sorted(results, key=lambda r: r["id"]),
        "models": models,
    }
    found = sorted((p["definition"], p["study"]["name"], p["direction"]) for p in _disagreements(out))
    if (found != claimed or any(type(total) is not int for total in totals)
            or totals != (len(claimed), sum(len(m["versions"]) for m in models.values()))):  # fmt: skip
        raise EvalError("register_contradicts_itself", f"{len(claimed)} pairs named, {len(found)} found in its rows")
    return out


def _absent(study: Json) -> str:
    return "missing" if study["discovery"] == "no_results" else "unread"


def _raw_status(raw: object) -> dict[str, str]:
    return {"recorded_status": raw} if isinstance(raw, str) and raw not in OUTCOMES else {}


def _recorded(row: Json) -> str | None:
    raw: str | None = row.get("recorded_status", row["state"] if row["state"] in OUTCOMES else None)
    return raw


def _disagreements(view: Json) -> list[Json]:
    """Preserve every differing experiment and study status in the public product contract."""
    experiments = {r["key"]["definition"]: r for r in view["results"] if r["source"]["kind"] == "experiment"}
    out = []
    for study in view["results"]:
        name = study["key"]["definition"]
        if study["source"]["kind"] != "registered_study" or (experiment := experiments.get(name)) is None:
            continue
        left, right = _recorded(experiment), _recorded(study)
        if left is not None and right is not None and left != right:
            out.append(
                {
                    "definition": name,
                    "experiment": experiment["source"] | {"result": experiment["id"]},
                    "study": study["source"] | {"result": study["id"]},
                    "direction": f"experiment_{left}_study_{right}",
                }
            )
    return out


# ---------------------------------------------------------------- what a reviewer is asked


def _questions(
    kind: str, differs: Sequence[str], unstated: Sequence[str], model: Json, *, opposite: bool
) -> list[Json]:
    out = []
    if "protocol" in differs:
        out.append(("protocols", "Which of the two questions does the intended use depend on, or both?"))
        out.append(("equivalence", "Is there a written review that calls the two protocols equivalent?"))
    if kind == "comparable_conflict":
        out.append(("conflict", "Both answer one question in opposite ways. Which run is wrong, and why?"))
    if kind == "comparable_inconclusive":
        out.append(("inconclusive", "Which additional evidence would let the inconclusive run answer the question?"))
    if "version" in unstated:
        out.append(("version", "Which declared version, by its file digest, did each of them run?"))
    if model["names_on_two_files"]:
        names = ", ".join(model["names_on_two_files"])
        out.append(("version_name", f"One version name stands on two files ({names}). Which file is meant?"))
    if rest := [x for x in unstated if x != "version"]:
        out.append(("unstated", f"What do both protocols say about: {', '.join(rest)}?"))
    limit = (
        "Which uses does the failed result exclude until it is explained?"
        if opposite
        else ("Which uses lack evidence until the different recorded outcomes are explained?")
    )
    out.append(("limit", limit))
    return [{"id": name, "question": text} for name, text in out]


def report(view: Json, reviews: Sequence[Json] = (), *, as_of: date | None = None) -> Json:
    """Each recorded disagreement, once, with both outcomes and what is open about it."""
    held = {r["id"]: r for r in view["results"]}
    same = equivalences(reviews, as_of=as_of)
    affected = []
    for pair in _disagreements(view):
        a, b = held[pair["experiment"]["result"]], held[pair["study"]["result"]]
        model = view["models"][pair["definition"]]
        kind, differs, unstated = classify(a, b, same)
        affected.append(
            {
                # With the outcomes: a decision about one outcome says nothing about a later one.
                "claim": digest([[r["id"], _recorded(r)] for r in (a, b)]),
                "definition": pair["definition"],
                "class": kind,
                "differs": differs,
                "unstated": unstated,
                "direction": pair["direction"],
                "results": [_line(a), _line(b)],
                "admission": model["admission"],
                "routed": model["routed"],
                "questions": _questions(kind, differs, unstated, model, opposite=pair["direction"] in _OPPOSITE),
                "state": "open",
            }
        )
    counts = Counter(classify(a, b, same)[0] for a, b in _pairs(view))
    expanded = bool(
        reviews or counts["comparable_inconclusive"] or any(r["direction"] not in _OPPOSITE for r in affected)
    )
    classes = (*CLASSES, "comparable_inconclusive") if expanded else CLASSES
    body = {
        "schema": EXPANDED_REPORT if expanded else REPORT,
        "source": view["source"],
        "affected": sorted(affected, key=lambda row: row["claim"]),
        "all_pairs_of_one_model": {name: counts[name] for name in classes},
        "standing": [_standing(name, m) for name, m in sorted(view["models"].items())],
        "adjudicated_here": False,
        "qualified": False,
    }
    if reviews and as_of is not None:
        body["equivalence_reviews"] = {
            "as_of": as_of.isoformat(),
            "digests": sorted(digest(review) for review in reviews),
        }
    return {**body, "digest": digest(body)}


def _line(r: Json) -> Json:
    return {
        "result": r["id"],
        **r["source"],
        "protocol": r["key"]["protocol"],
        "outcome": r["state"],
        **_raw_status(r.get("recorded_status")),
        "scope": r["scope"],
    }


def _pairs(view: Json) -> Iterable[tuple[Json, Json]]:
    by: dict[str, list[Json]] = {}
    for r in view["results"]:
        by.setdefault(r["key"]["definition"], []).append(r)
    for mine in by.values():
        yield from itertools.combinations(mine, 2)


def _standing(name: str, model: Json) -> Json:
    """Admitted evidence, code that can be rebuilt, and a route are three things. None stands for another."""
    admitted = [v for v, x in model["versions"].items() if x["relation"] == "admitted_version"]
    why = []
    if model["admission"] != "experiment_passed":
        why.append(f"admission:{model['admission']}")
    if model["routed"] and model["admission"] == "no_admitted_evidence":
        why.append("routed_without_admitted_evidence")
    why += [f"dependencies:{model['versions'][v]['dependencies']}" for v in admitted]
    why = [w for w in why if w != "dependencies:complete"]
    if not admitted:
        why.append("no_admitted_version")
    if model["names_on_two_files"]:
        why.append("version_name_on_two_files")
    return {
        "definition": name,
        "experiment_id": model["experiment_id"],
        "admission": model["admission"],
        "routed": model["routed"],
        "admitted_versions": admitted,
        "open": why,
    }


# ---------------------------------------------------------------- generations


_RESOLUTION = {"claim", "says", "by", "basis", "decided_at"}
SAYS = ("both_stand_for_their_question", "study_limits_use", "experiment_withdrawn", "study_withdrawn")


def generation(
    found: Json, previous: Json | None = None, resolutions: Sequence[Json] = (), withdrawn: Collection[str] = ()
) -> Json:
    """The next state of the evidence. It names the one before and changes nothing in it. Both outcomes stay."""
    if digest({k: v for k, v in found.items() if k != "digest"}) != found["digest"]:
        raise EvalError("report_altered")
    if previous is not None:
        check_generation(previous)
    claims = {row["claim"]: row for row in found["affected"]}
    _once((r["claim"] for r in resolutions), "resolution")
    for r in resolutions:
        if set(r) != _RESOLUTION or r["says"] not in SAYS or not _SHA.fullmatch(r["basis"]):
            raise EvalError("resolution_fields")
        if r["claim"] not in claims:
            raise EvalError("resolution_of_unknown_claim", r["claim"])
        if r["by"]["kind"] != "human":
            raise EvalError("resolution_not_by_a_person")
    if previous is not None:
        # What was withdrawn or decided stays so. A later generation adds to it.
        if missing := set(previous["withdrawn"]) - set(withdrawn):
            raise EvalError("withdrawal_forgotten", ", ".join(sorted(missing)))
        kept = {digest(r) for r in resolutions}
        if any(digest(r) not in kept and r["claim"] in claims for r in previous["resolutions"]):
            raise EvalError("resolution_forgotten")
    gone = set(withdrawn)
    decided = {r["claim"] for r in resolutions if r["basis"] not in gone}
    body = {
        "schema": GENERATION,
        "number": 1 if previous is None else previous["number"] + 1,
        "previous": None if previous is None else previous["digest"],
        "report": found["digest"],
        "claims": [
            {**row, "state": _state(row, decided, gone, found["source"]["sha256"])} for row in found["affected"]
        ],
        "resolutions": sorted(resolutions, key=lambda r: r["claim"]),
        "withdrawn": sorted(gone),
        "qualified": False,
    }
    if previous is not None and {k: v for k, v in body.items() if k not in ("number", "previous")} == {
        k: v for k, v in previous.items() if k not in ("number", "previous", "digest")
    }:
        raise EvalError("generation_without_change")
    return {**body, "digest": digest(body)}


def _state(row: Json, decided: Collection[str], gone: Collection[str], source: str) -> str:
    if source in gone or any({r["result"], r["protocol"]} & set(gone) for r in row["results"]):
        return "source_withdrawn"
    return "decided" if row["claim"] in decided else "open"


def check_generation(held: Json) -> None:
    if held.get("schema") != GENERATION or digest({k: v for k, v in held.items() if k != "digest"}) != held["digest"]:
        raise EvalError("generation_altered")


def recommend(held: Json, subject: str, text: str) -> Json:
    """Advice for a reviewer. It counts for this generation alone, and never allows anything."""
    check_generation(held)
    body = {"generation": held["digest"], "subject": subject, "text": text, "decides": False}
    return {**body, "digest": digest(body)}


def stands(advice: Json, latest: Json) -> str | None:
    """Why this advice no longer counts, or nothing. Any newer generation ends it."""
    check_generation(latest)
    if digest({k: v for k, v in advice.items() if k != "digest"}) != advice["digest"]:
        return "recommendation_altered"
    return None if advice["generation"] == latest["digest"] else "evidence_generation_changed"
