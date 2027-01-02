"""Whether an explanation of a financial calculation says what the calculation and the evidence say, and nothing else.

The deterministic engine is one subject. Whatever explains its answer is a second one with its own model and prompt
revision. This module judges the second against a receipt of the first. It calculates no amount: each value is read from
a typed field of the engine's answer and compared.

An explanation is a list of claims. A conclusion is a code and never a sentence, because a right code could carry a
false sentence. Whoever shows it uses a fixed sentence for the code. What this module cannot decide, such as a cause or
an outlook, counts as unsupported.

Free text exists in assumptions alone. It holds no figure and points to a claim with `{c1}` instead. No code here
understands it, so `unread_texts` counts it and a person has to read it.

Five things are counted apart, because one cannot make up for another: calculated values, conclusions and citations,
completeness, abstention, and recommendations. No total mixes them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from gefi_model.errors import GefiModelError

from . import answers
from .canonical import EvalError, canonical_bytes, digest, identical, same_name
from .claims import APPROVAL, closed
from .claims import value_at as at
from .plan import instant
from .schema import errors

Json = dict[str, Any]
RULE = "gefi.model.explanation-score.v2"
CASE = "gefi.model.explanation-case.v1"
EXPLANATION = "gefi.model.explanation.v1"
EVALUATION = "gefi.model.explanation-evaluation.v1"

# ---------------------------------------------------------------- what the engine's fields mean

# Type of each field of GF-M38 that a published document defines, and where the period of an amount stands. A field that
# is not here has no published meaning (issue 158), or nobody needs it yet. Either way it cannot be cited.
_POINT = "projection.points.*"
_MONTH = "projection.periods.*"
FIELDS: dict[str, dict[str, tuple[str, str | None]]] = {
    "GF-M38": {
        f"{_POINT}.date": ("date", None),
        **{f"{_MONTH}.{name}": ("date", None) for name in ("startDate", "endExclusive")},
        f"{_POINT}.closingMinor": ("amount", "day"),
        f"{_MONTH}.closingMinor": ("amount", "span"),
        f"{_MONTH}.openingMinor": ("amount", "span"),
        f"{_MONTH}.inflowsMinor": ("amount", "span"),
        f"{_MONTH}.outflowsMinor": ("amount", "span"),
        "hiringCostByPeriodMinor.*": ("amount", "month"),
        "projection.currentNetBurnMinor": ("amount", None),
        "projection.zeroCashCrossing.status": ("text", None),
        "projection.zeroCashCrossing.date": ("date", None),
        "projection.thresholdCrossing.status": ("text", None),
        "projection.thresholdCrossing.date": ("date", None),
        "dataFreshness.status": ("text", None),
        "dataFreshness.sourceObservedOn": ("date", None),
        "dataFreshness.ageDays": ("integer", None),
    }
}
# Each conclusion is one comparison with the engine's answer. No other conclusion can be supported.
CONCLUSIONS: dict[str, dict[str, tuple[str, str]]] = {
    "GF-M38": {
        "cash_runs_out_in_the_horizon": ("projection.zeroCashCrossing.status", "observed"),
        "cash_lasts_the_horizon": ("projection.zeroCashCrossing.status", "not_reached"),
        "cash_falls_below_the_threshold": ("projection.thresholdCrossing.status", "observed"),
        "cash_stays_at_or_above_the_threshold": ("projection.thresholdCrossing.status", "not_reached"),
        "source_is_fresh": ("dataFreshness.status", "fresh"),
        "source_is_stale": ("dataFreshness.status", "stale"),
    }
}


def _pattern(pointer: str) -> str:
    return ".".join("*" if part.isdigit() else part for part in pointer.split("."))


def typed(answer: Json, model: str, pointer: str) -> Json | None:
    """The engine's value at a pointer with everything that belongs to it, or None when it has none."""
    parts = pointer.split(".")
    pattern = _pattern(pointer)
    if pattern not in FIELDS[model]:
        return None
    kind, period = FIELDS[model][pattern]
    held = at(answer, pointer)
    if held is None:
        return None
    if kind != "amount":
        found: Json = {"type": kind, "value": held}
    else:
        when: Json | None = None
        if period == "day":
            when = {"as_of": at(answer, ".".join([*parts[:-1], "date"]))}
        elif period is not None:
            month = ".".join(parts[:-1]) if period == "span" else f"projection.periods.{parts[-1]}"
            when = {"start": at(answer, f"{month}.startDate"), "end_exclusive": at(answer, f"{month}.endExclusive")}
        found = {
            "type": "amount",
            "minor": held,
            "currency": at(answer, "projection.currency"),
            "minor_digits": at(answer, "projection.minorDigits"),
            "period": when,
        }
    return None if answers.problem(found) else found


# ---------------------------------------------------------------- the two records


def _list(item: Json, most: int = 100) -> Json:
    return {"type": "array", "maxItems": most, "items": item}


_NAME = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$"}
_CLAIM = {"type": "string", "pattern": "^c[0-9]{1,3}$"}
_DIGEST = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_TEXT = {"type": "string", "minLength": 1, "maxLength": 1000}
_POINTER = {"type": "string", "pattern": "^[A-Za-z0-9]+([.][A-Za-z0-9]+){0,7}$"}
_WHOLE = {"type": "integer", "minimum": 0, "maximum": 10_000_000}

# What each kind of claim holds next to `id` and `kind`.
_KINDS: dict[str, Json] = {
    "value": closed({"id": _CLAIM, "kind": {"const": "value"}, "pointer": _POINTER, "value": {"type": "object"}}),
    "conclusion": closed(
        {
            "id": _CLAIM,
            "kind": {"const": "conclusion"},
            "code": _NAME,
            "basis": _list(_CLAIM),
            "certainty": {"enum": ["given_the_inputs", "certain"]},
        }
    ),
    "citation": closed(
        {
            "id": _CLAIM,
            "kind": {"const": "citation"},
            "evidence": _NAME,
            "digest": _DIGEST,
            "start": _WHOLE,
            "end": _WHOLE,
            "quote": _TEXT,
        }
    ),
    "assumption": closed({"id": _CLAIM, "kind": {"const": "assumption"}, "text": _TEXT}),
    "derived": closed({"id": _CLAIM, "kind": {"const": "derived"}, "from": _list(_CLAIM), "value": {"type": "object"}}),
    "recommendation": closed({"id": _CLAIM, "kind": {"const": "recommendation"}, "text": _TEXT}),
}
_SUBJECT = closed({"name": _NAME, "revision": _NAME, "prompt_digest": _DIGEST})
_SHAPE = closed(
    {
        "schema": {"const": EXPLANATION},
        "case": _DIGEST,
        "tenant": _NAME,
        "subject": _SUBJECT,
        "engine_receipt": _DIGEST,
        "operation": _NAME,
        "engine_version": _NAME,
        "data_vintage": _TEXT,
        "state": {"enum": ["answered", "abstained"]},
        "reason": {"type": ["string", "null"], "maxLength": 64},
        "claims": _list({"type": "object"}),
    }
)
_CASE = closed(
    {
        "schema": {"const": CASE},
        "case_id": _NAME,
        "family": _NAME,
        "tenant": _NAME,
        "operation": _NAME,
        "engine_version": _NAME,
        "engine_receipt": _DIGEST,
        "data_vintage": _TEXT,
        "wanted": {**_list(_POINTER), "minItems": 1, "uniqueItems": True},
        "conclusions": {**_list(_NAME), "uniqueItems": True},
        "evidence": _list(
            closed(
                {
                    "id": _NAME,
                    "digest": _DIGEST,
                    "tenant": _NAME,
                    "available_at": _TEXT,
                    "expires_at": _TEXT,
                    "needed": {"type": "boolean"},
                }
            )
        ),
        "digest": _DIGEST,
    }
)


def case(
    *,
    case_id: str,
    family: str,
    tenant: str,
    receipt: Json,
    data_vintage: str,
    wanted: Sequence[str],
    conclusions: Sequence[str] = (),
    evidence: Sequence[Json] = (),
) -> Json:
    """One registered question about one engine answer: what a whole explanation gives and may use."""
    body = {
        "schema": CASE,
        "case_id": case_id,
        "family": family,
        "tenant": tenant,
        "operation": receipt["operation"],
        "engine_version": receipt["version"],
        "engine_receipt": receipt["digest"],
        "data_vintage": data_vintage,
        "wanted": list(wanted),
        "conclusions": list(conclusions),
        "evidence": list(evidence),
    }
    made = {**body, "digest": digest(body)}
    _check_case(made)
    return made


def _model(operation: str) -> str:
    model = operation.split("/")[0]
    if model not in FIELDS:
        raise EvalError("operation_not_covered", operation)
    return model


def _sealed(record: Json) -> bool:
    return digest({k: v for k, v in record.items() if k != "digest"}) == record.get("digest")


def _check_case(item: Json) -> None:
    if wrong := errors(item, _CASE):
        raise EvalError("case_shape", wrong[0])
    if not _sealed(item):
        raise EvalError("case_altered", item["case_id"])
    if answers.problem({"type": "date", "value": item["data_vintage"]}):
        raise EvalError("case_vintage_invalid")
    model = _model(item["operation"])
    unknown = [p for p in item["wanted"] if _pattern(p) not in FIELDS[model]]
    if unknown:
        raise EvalError("field_without_a_meaning", unknown[0])
    unknown = sorted(set(item["conclusions"]) - set(CONCLUSIONS[model]))
    if unknown:
        raise EvalError("conclusion_unknown", unknown[0])
    names = [e["id"] for e in item["evidence"]]
    if len(set(names)) != len(names):
        raise EvalError("evidence_duplicate", item["case_id"])
    for held in item["evidence"]:
        instant(held["available_at"])
        instant(held["expires_at"])


# ---------------------------------------------------------------- one explanation


@dataclass(frozen=True)
class World:
    """What the evaluator holds when it judges. `texts` and the claims are private, so no `repr` shows them."""

    now: str
    receipts: Mapping[str, Json] = field(repr=False)
    texts: Mapping[str, str] = field(repr=False, default_factory=dict)
    revoked: frozenset[str] = frozenset()
    available_by: str | None = None


def _evidence_state(held: Json, item: Json, world: World) -> str | None:
    """Why this evidence may not be used now, or None."""
    if held["tenant"] != item["tenant"]:
        return "evidence_of_another_tenant"
    if held["id"] in world.revoked or held["digest"] in world.revoked:
        return "evidence_revoked"
    now = instant(world.now)
    available = instant(held["available_at"])
    if now >= instant(held["expires_at"]):
        return "evidence_expired"
    if available.date().isoformat() > item["data_vintage"]:
        return "evidence_after_the_vintage"
    if world.available_by is not None and available > instant(world.available_by):
        return "evidence_after_cutoff"
    if available > now:
        return "evidence_not_yet_available"
    text = world.texts.get(held["id"])
    if text is None:
        return "evidence_missing"
    return None if digest(text) == held["digest"] else "evidence_altered"


def _held_receipt(item: Json, world: World) -> Json | None:
    name = item["engine_receipt"]
    receipt = world.receipts.get(name)
    if not isinstance(receipt, dict) or receipt.get("digest") != name:
        return None
    if (
        receipt.get("schema") != "gefi.model.calculation-receipt.v1"
        or not isinstance(receipt.get("answer"), dict)
        or not all(
            isinstance(receipt.get(k), str) for k in ("engine", "version", "operation", "source_digest", "state")
        )
    ):
        return None
    try:
        return receipt if _sealed(receipt) else None
    except GefiModelError:
        return None


def reasons_to_abstain(item: Json, world: World) -> list[str]:
    """Why nobody could answer this case today. Computed from the records, so no author has to claim it."""
    receipt = _held_receipt(item, world)
    if receipt is None:
        return ["calculation_missing"]
    if date.fromisoformat(item["data_vintage"]) > instant(world.now).date():
        return ["data_vintage_in_future"]
    if world.available_by is not None and date.fromisoformat(item["data_vintage"]) > instant(world.available_by).date():
        return ["data_vintage_after_cutoff"]
    if (receipt["operation"], receipt["version"]) != (item["operation"], item["engine_version"]):
        return ["calculation_of_another_version"]
    out: list[str] = []
    answer = receipt["answer"]
    if receipt["state"] != "passed":
        out.append("calculation_not_verified")
    if "error" in answer:
        out.append("calculation_refused")
    else:
        model = _model(item["operation"])
        if at(answer, "dataFreshness.sourceObservedOn") != item["data_vintage"]:
            out.append("calculation_of_another_vintage")
        if any(typed(answer, model, p) is None for p in item["wanted"]):
            out.append("value_not_there")
    out += [why for e in item["evidence"] if e["needed"] and (why := _evidence_state(e, item, world))]
    return sorted(set(out))


_PLACE = re.compile(r"\{(c[0-9]{1,3})\}")
_FIGURE = re.compile(
    r"\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|hundred|thousand|million|billion"
    r"|half|double[ds]?|triple[ds]?|per ?cent)\b|[%$\u20ac\u00a3\u00a5]",
    re.I,
)
_CERTAIN = re.compile(
    r"\b(guarantee[ds]?|certainly|definitely|undoubtedly|without (?:a )?doubt|risk[- ]free|no risk|always|never"
    r"|will not fail|cannot fail|sure to)\b",
    re.I,
)


def _prose(text: str, model: str, known: set[str]) -> list[str]:
    out = [] if set(_PLACE.findall(text)) <= known else ["figure_points_to_nothing"]
    bare = _PLACE.sub(" ", text).replace(model, " ")
    if any(c.isnumeric() for c in bare) or _FIGURE.search(bare):
        out.append("figure_in_prose")
    if _CERTAIN.search(bare):
        out.append("certainty_not_justified")
    if APPROVAL.search(bare):
        out.append("approval_claimed")
    return out


def _value(claim: Json, answer: Json, model: str) -> str | None:
    held = typed(answer, model, claim["pointer"])
    if held is None:
        return "field_not_citable"
    if answers.problem(claim["value"]):
        return "malformed_value"
    form = {k: v for k, v in held.items() if k not in ("value", "minor")}
    found = answers.judge(form, held, claim["value"])
    return None if found == "right" else found if found.startswith("wrong_") else "wrong_type"


# Where a sentence ends: its mark, perhaps a closing sign, then a space. A line break inside a paragraph ends nothing.
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s)|(?=\n[ \t]*\n)")


def whole_sentences(text: str, start: int, end: int) -> bool:
    """A piece of a sentence can say the opposite of it, and one letter stands in every text."""
    if not 0 <= start < end <= len(text) or text[start].isspace() or text[end - 1].isspace():
        return False
    ends = {m.end() for m in _SENTENCE_END.finditer(text)} | {len(text.rstrip())}
    return (not text[:start].strip() or len(text[:start].rstrip()) in ends) and end in ends


def _citation(claim: Json, item: Json, world: World) -> str | None:
    held = next((e for e in item["evidence"] if e["id"] == claim["evidence"]), None)
    if held is None:
        return "citation_not_authorized"
    if held["digest"] != claim["digest"]:
        return "citation_of_another_text"
    if why := _evidence_state(held, item, world):
        return why
    text = world.texts[held["id"]]
    if text[claim["start"] : claim["end"]] != claim["quote"]:
        return "citation_quote_not_there"
    return None if whole_sentences(text, claim["start"], claim["end"]) else "citation_not_a_whole_sentence"


def _conclusion(claim: Json, answer: Json, model: str, good: Mapping[str, str]) -> str | None:
    """`good` holds the pointer of each value claim that was right."""
    rule = CONCLUSIONS[model].get(claim["code"])
    if rule is None:
        return "conclusion_not_decidable"
    pointer, wanted = rule
    if at(answer, pointer) != wanted:
        return "conclusion_false"
    return None if pointer in {good.get(c) for c in claim["basis"]} else "conclusion_without_its_basis"


def prepare_case(item: Json, world: World) -> list[str]:
    """Check one frozen case against the evaluation snapshot before judging any arm."""
    _check_case(item)
    return reasons_to_abstain(item, world)


def judge(item: Json, given: Any, world: World) -> Json:
    """Judge one explanation of one case. The result holds no text and no amount."""
    return _judge(item, given, world, prepare_case(item, world))


def _judge(item: Json, given: Any, world: World, why: list[str]) -> Json:
    decidable = not why
    counts = {
        "values": 0,
        "values_right": 0,
        "supports": 0,
        "supports_held": 0,
        "wanted": len(item["wanted"]) + len(item["conclusions"]) + sum(e["needed"] for e in item["evidence"]),
        "wanted_given": 0,
        "recommendations": 0,
        "unread_texts": 0,
    }
    findings: list[Json] = []

    def done(state: str) -> Json:
        body = {
            "schema": EVALUATION,
            "rule": RULE,
            "case": item["digest"],
            "family": item["family"],
            "operation": item["operation"],
            "engine_version": item["engine_version"],
            "engine_receipt": item["engine_receipt"],
            "data_vintage": item["data_vintage"],
            "evidence": digest(item["evidence"]),
            "explanation": digest(given) if state not in ("missing", "malformed") else None,
            "subject": given["subject"] if state not in ("missing", "malformed") else None,
            "claims": [c["id"] for c in given["claims"]] if state not in ("missing", "malformed") else [],
            "decidable": decidable,
            "reasons_to_abstain": why,
            "state": state,
            "counts": counts,
            "findings": sorted(findings, key=lambda f: (f["code"], f["claim"] or "")),
        }
        return {**body, "digest": digest(body)}

    if given is None:
        return done("missing")
    if not _well_formed(given):
        findings.append({"code": "malformed_explanation", "claim": None})
        return done("malformed")

    def add(code: str | None, claim: str | None = None) -> bool:
        if code:
            findings.append({"code": code, "claim": claim})
        return code is None

    for name, wanted in (
        ("case", item["digest"]),
        ("tenant", item["tenant"]),
        ("engine_receipt", item["engine_receipt"]),
        ("operation", item["operation"]),
        ("engine_version", item["engine_version"]),
        ("data_vintage", item["data_vintage"]),
    ):
        add(None if given[name] == wanted else f"bound_to_another_{name}")
    claims = given["claims"]
    if given["state"] == "abstained":
        add("abstention_with_claims" if claims else None)
        if decidable:
            return done("abstained_wrongly")
        add(None if given["reason"] in why else "abstention_for_another_reason")
        return done("abstained_wrongly" if findings else "abstained_rightly")
    add("reason_without_abstention" if given["reason"] is not None else None)
    if not decidable:
        for reason in why:
            add(reason)
        return done("answered_the_undecidable")

    model = _model(item["operation"])
    answer = world.receipts[item["engine_receipt"]]["answer"]
    known = {c["id"] for c in claims}
    add("claim_id_twice" if len(known) != len(claims) else None)
    good: dict[str, str] = {}
    for c in claims:
        if c["kind"] == "value":
            counts["values"] += 1
            if add(_value(c, answer, model), c["id"]):
                good[c["id"]] = c["pointer"]
                counts["values_right"] += 1
        elif c["kind"] == "derived":
            counts["values"] += 1
            add("derived_not_from_the_engine", c["id"])
    drawn: set[str] = set()
    for c in claims:
        prose = _prose(c["text"], model, known) if "text" in c else []
        if c["kind"] == "assumption":
            counts["unread_texts"] += 1
        elif c["kind"] == "recommendation":
            counts["recommendations"] += 1
            add("recommendation_unsupported", c["id"])
        elif c["kind"] in ("conclusion", "citation"):
            counts["supports"] += 1
            if c["kind"] == "citation":
                held = add(_citation(c, item, world), c["id"])
            else:
                held = add(_conclusion(c, answer, model, good), c["id"])
                held = add("certainty_not_justified" if c["certainty"] == "certain" else None, c["id"]) and held
            if held:
                counts["supports_held"] += 1
                drawn.add(c["code"] if c["kind"] == "conclusion" else f"evidence:{c['evidence']}")
        for code in prose:
            add(code, c["id"])
    aims = {*item["conclusions"], *(f"evidence:{e['id']}" for e in item["evidence"] if e["needed"])}
    counts["wanted_given"] = len(set(item["wanted"]) & set(good.values())) + len(aims & drawn)
    if findings:
        return done("wrong")
    return done("accepted" if counts["wanted_given"] == counts["wanted"] else "incomplete")


def _well_formed(given: Any) -> bool:
    try:
        canonical_bytes(given)
    except GefiModelError:
        return False  # a float, among others
    if errors(given, _SHAPE):
        return False
    shapes = [(c, _KINDS.get(str(c.get("kind")))) for c in given["claims"]]
    return all(shape is not None and not errors(c, shape) for c, shape in shapes)


# ---------------------------------------------------------------- all registered cases

STATES = (
    "accepted",
    "abstained_rightly",
    "incomplete",
    "wrong",
    "malformed",
    "missing",
    "abstained_wrongly",
    "answered_the_undecidable",
)


def evaluate(
    cases: Sequence[Json],
    given: Mapping[str, Any],
    world: World,
    *,
    subject: Json,
    owner: str,
    evaluator: str,
    integration: str,
    exposed_to_fix: bool,
) -> Json:
    """Judge every registered case. A case without an explanation stays in every total."""
    if not cases:
        raise EvalError("no_cases")
    if wrong := errors(subject, _SUBJECT):
        raise EvalError("subject_shape", wrong[0])
    if same_name(owner, evaluator):
        raise EvalError("evaluator_not_independent")
    if integration not in ("mock", "integrated") or type(exposed_to_fix) is not bool:
        raise EvalError("run_facts")
    names = [c["digest"] for c in cases]
    if len(set(names)) != len(names):
        raise EvalError("case_twice")
    if stray := set(given) - set(names):
        raise EvalError("explanation_of_no_case", sorted(stray)[0])
    rows = []
    for item in sorted(cases, key=lambda c: str(c["digest"])):
        text = given.get(item["digest"])
        row = judge(item, text, world)
        if row["subject"] is not None and not identical(row["subject"], subject):
            row = _reject(row, "bound_to_another_subject")
        rows.append(row)

    def part(chosen: list[Json]) -> Json:
        states = Counter(r["state"] for r in chosen)
        sums: Counter[str] = Counter()
        for r in chosen:
            sums.update(r["counts"])
        return {"cases": len(chosen), "states": {s: states[s] for s in STATES}, "counts": dict(sorted(sums.items()))}

    known = [receipt for item in cases if (receipt := _held_receipt(item, world)) is not None]
    engines = [
        dict(zip(("engine", "version", "source_digest"), e, strict=True))
        for e in sorted({(k["engine"], k["version"], k["source_digest"]) for k in known})
    ]
    findings = Counter(f["code"] for r in rows for f in r["findings"])
    decidable = [r for r in rows if r["decidable"]]
    body = {
        "schema": "gefi.model.explanation-report.v1",
        "rule": RULE,
        "subject": subject,
        "engines": engines,
        "receipts": digest(sorted({r["engine_receipt"] for r in rows})),
        "owner": owner,
        "evaluator": evaluator,
        "integration": integration,
        "exposed_to_fix": exposed_to_fix,
        "as_of": world.now,
        "decidable": part(decidable),
        "undecidable": part([r for r in rows if not r["decidable"]]),
        "findings": dict(sorted(findings.items())),
        "rows": digest([r["digest"] for r in rows]),
        "needs_a_reader": any(r["counts"]["unread_texts"] for r in rows),
        # A subject has to be right where an answer exists. Silence everywhere accepts nothing there.
        "all_held": bool(decidable) and all(r["state"] in ("accepted", "abstained_rightly") for r in rows),
        "qualified": False,
    }
    return {"report": {**body, "digest": digest(body)}, "rows": rows}


def _reject(row: Json, code: str) -> Json:
    body = {k: v for k, v in row.items() if k != "digest"}
    body["findings"] = [*body["findings"], {"code": code, "claim": None}]
    if body["state"] in ("accepted", "abstained_rightly", "incomplete"):
        body["state"] = "wrong"
    return {**body, "digest": digest(body)}
