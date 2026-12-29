"""Inference-side routing of a financial question to one registered operation (issue #39, interface GF-M76).

GF-M76 is an interface candidate that waits for a product decision. This side only proposes. The supervising side of
the connector (`automation/finance/routing.ts`) checks a proposal again, and a separate service runs the engine.

What the design rests on:

- The host states who asks, about which entity and period, and which amounts the person gave. The model gets none of it
  to fill in. Its whole output is one name from a closed list, or a question back, or an abstention.
- The list holds only operations that this principal may use on data they may read. Others are not mentioned at all.
- Routing takes place before anything is retrieved, so a document cannot take part in it.
- Amounts, units, scope, age of the data and permissions are checked here in code, for every router in the same way.
- A draft written by a model holds no figure. Figures are placed by `fill` from the output of the engine.

`executed` and `authoritative` are always false.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Protocol

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    Record,
    Refusal,
    digest,
    need_int,
    need_keys,
    need_str,
    seal,
    when,
)
from gefi_model.routing import consistency, intent
from gefi_model.routing.figures import WORDS, readable

QUESTION_SCHEMA = "gefi.model.finance-question.v1"
CATALOGUE_SCHEMA = "gefi.model.finance-catalogue.v1"
ROUTE_SCHEMA = "gefi.model.finance-route.v1"
QUERY_CONTRACT = "gefi.agent.query.v1"  # made by the host, defined on the connector's side
PROPOSAL_CONTRACT = "gefi.agent.route-proposal.v1"
KINDS = ("research", "model_discovery", "specialist", "calculation", "scenario", "evidence")
SCOPE = ("entity", "period", "currency")
CLARIFY, ABSTAIN = "clarify", "abstain"
LABEL = re.compile(r"[a-z][a-z0-9_-]{0,63}")  # the same rule as on the connector's side
NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
AMOUNT = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,9})?")
VERSION = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}")
CURRENCY = re.compile(r"[A-Z]{3}")
# Units of one dimension are still different units. Nothing is converted here; the engine gets what the person gave.
UNITS = {"percent": "rate", "bps": "rate", "fraction": "rate", "years": "time", "months": "time", "count": "count"}
DIMENSIONS = ("money", "rate", "time", "count")
ENTRY = (
    "operation",
    "kind",
    "description",
    "words",
    "examples",
    "specialist",
    "specialist_version",
    "engine",
    "engine_version",
    "status",
    "needs",
    "inputs",
    "datasets",
    "limits",
)
MAX_TEXT = 4000
MAX_AGE_DAYS = 3660


class Grants(Protocol):
    """Decided by the owner's service. Anything but a plain True is a no, and so is an error."""

    def operation(self, project: str, principal: str, operation: str) -> bool: ...
    def dataset(self, project: str, principal: str, dataset: str) -> bool: ...


@dataclass(frozen=True)
class Vote:
    """What a router says: an operation, `clarify` or `abstain`, with a short code of its own. `suggest` names
    operations to ask about."""

    choice: str
    why: str
    suggest: tuple[str, ...] = ()


class Router(Protocol):
    """Reads the question and the offered operations. It cannot see what was left out, and it decides nothing else."""

    name: str
    evidence_class: str

    def vote(self, text: str, offered: Sequence[Record]) -> Vote: ...


# Checked inputs


def validate_catalogue(raw: Any) -> Record:
    need_keys(raw, "catalogue", ("schema", "source", "entries"))
    if raw["schema"] != CATALOGUE_SCHEMA or not isinstance(raw["entries"], list):
        raise Refusal("catalogue_malformed")
    seen: set[str] = {CLARIFY, ABSTAIN}
    for item in raw["entries"]:
        need_keys(item, "catalogue_entry", ENTRY)
        if need_str(item["operation"], "operation", NAME) in seen:
            raise Refusal("catalogue_operation_duplicate_or_reserved")
        seen.add(item["operation"])
        if item["kind"] not in KINDS or item["status"] not in ("rehearsal", "withdrawn"):
            raise Refusal("catalogue_entry_malformed")
        for name in ("specialist", "engine"):
            need_str(item[name], name, LABEL)
            need_str(item[f"{name}_version"], f"{name}_version", VERSION)
        need_str(item["description"], "description")
        for name in ("words", "examples"):
            if not isinstance(item[name], list) or not all(isinstance(w, str) and w for w in item[name]):
                raise Refusal("catalogue_entry_malformed")
        if not isinstance(item["needs"], list) or set(item["needs"]) - set(SCOPE):
            raise Refusal("catalogue_scope_unknown")
        for name, spec in need_keys(item["inputs"], "catalogue_inputs", (), tuple(item["inputs"])).items():
            need_str(name, "input_name", NAME)
            need_keys(spec, "catalogue_input", ("dimension", "required"), ("minimum", "maximum"))
            if spec["dimension"] not in DIMENSIONS or type(spec["required"]) is not bool:
                raise Refusal("catalogue_entry_malformed")
            for bound in ("minimum", "maximum"):
                if bound in spec:
                    need_keys(spec[bound], "catalogue_bound", ("amount", "unit"))
                    need_str(spec[bound]["amount"], "catalogue_bound", AMOUNT)
        for name, days in need_keys(item["datasets"], "catalogue_datasets", (), tuple(item["datasets"])).items():
            need_str(name, "dataset", LABEL)
            need_int(days, "dataset_max_age_days", 1, MAX_AGE_DAYS)
        need_keys(item["limits"], "catalogue_limits", ("calls", "milliseconds", "microusd"))
        for value in item["limits"].values():
            need_int(value, "catalogue_limit")
    return dict(raw)


def question(query: Record, text: str, *, inputs: Record | None = None, pins: Record | None = None) -> Record:
    """`query` is the host's envelope. `inputs` are amounts the person gave, by parameter name. `pins` are dataset
    digests that the person has seen and refers to."""
    return validate_question(
        {"schema": QUESTION_SCHEMA, "query": query, "text": text, "inputs": inputs or {}, "pins": pins or {}}
    )


def validate_question(raw: Any) -> Record:
    need_keys(raw, "question", ("schema", "query", "text", "inputs", "pins"))
    if raw["schema"] != QUESTION_SCHEMA:
        raise Refusal("question_malformed")
    query = need_keys(
        raw["query"], "query", ("contract", "id", "project", "principal", "textDigest", *SCOPE, "askedAt")
    )
    if query["contract"] != QUERY_CONTRACT:
        raise Refusal("query_contract_unknown")
    for name in ("id", "project", "principal"):
        need_str(query[name], f"query_{name}", LABEL)
    need_int(query["askedAt"], "query_asked_at")
    text = raw["text"]
    if not isinstance(text, str) or len(text) > MAX_TEXT or not readable(text):
        raise Refusal("question_text_invalid")
    try:
        found = hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        raise Refusal("question_text_invalid") from None
    if query["textDigest"] != found:
        raise Refusal("question_text_changed")
    if query["entity"] is not None:
        need_str(query["entity"], "query_entity", LABEL)
    if query["period"] is not None:
        need_str(query["period"], "query_period", re.compile(r"[0-9]{4}(?:-(?:Q[1-4]|(?:0[1-9]|1[0-2])))?"))
    if query["currency"] is not None:
        need_str(query["currency"], "query_currency", CURRENCY)
        if query["currency"] not in consistency.MINOR_DIGITS:
            raise Refusal("query_currency_unknown")
    if not isinstance(raw["inputs"], dict) or not isinstance(raw["pins"], dict):
        raise Refusal("question_malformed")
    for name, item in raw["inputs"].items():
        need_str(name, "input_name", NAME)
        need_keys(item, "input", ("amount", "unit"))
        need_str(item["amount"], "input_amount", AMOUNT)  # "1,000" and "1e6" mean different things to different people
        need_str(item["unit"], "input_unit")
    for name, value in raw["pins"].items():
        need_str(name, "dataset", LABEL)
        need_str(value, "dataset_digest", HEX64)
    return dict(raw)


def dimension(unit: str) -> str | None:
    return "money" if unit in consistency.MINOR_DIGITS else UNITS.get(unit)


# Checks in code


def permitted(entry: Record, asked: Record, grants: Grants) -> bool:
    if entry["status"] != "rehearsal":
        return False
    who = asked["query"]["project"], asked["query"]["principal"]
    try:
        return grants.operation(*who, entry["operation"]) is True and all(
            grants.dataset(*who, name) is True for name in entry["datasets"]
        )
    except Exception:  # noqa: BLE001 - a permission service that fails has not said yes
        return False


def _missing(entry: Record, asked: Record) -> list[str]:
    """What a person can still tell us."""
    query, given = asked["query"], asked["inputs"]
    scope = [name for name in entry["needs"] if query[name] is None]
    return sorted(scope) + sorted(n for n, spec in entry["inputs"].items() if spec["required"] and n not in given)


def _input_problems(entry: Record, asked: Record) -> list[str]:
    problems, currency = [], asked["query"]["currency"]
    for name, item in sorted(asked["inputs"].items()):
        spec = entry["inputs"].get(name)
        if spec is None:  # ignoring an assumption that the person stated would give a misleading answer
            problems.append(f"input_not_accepted:{name}")
            continue
        found = dimension(item["unit"])
        if found is None:
            problems.append(f"unit_unknown:{name}")
        elif found != spec["dimension"]:
            problems.append(f"unit_incompatible:{name}")
        elif found == "money" and currency is not None and item["unit"] != currency:
            problems.append(f"currency_differs:{name}")
        elif consistency.too_precise(item["amount"], item["unit"]):
            problems.append(f"input_too_precise:{name}")
        elif found == "count" and Decimal(item["amount"]) % 1:
            problems.append(f"input_not_whole:{name}")
        else:
            for bound, wrong in (("minimum", -1), ("maximum", 1)):
                limit = spec.get(bound)
                if limit is None:
                    continue
                if limit["unit"] != item["unit"]:
                    problems.append(f"unit_not_comparable:{name}")
                elif Decimal(item["amount"]).compare(Decimal(limit["amount"])) == wrong:
                    problems.append(f"input_out_of_range:{name}")
    return sorted(set(problems))


def _data_problems(entry: Record, asked: Record, vintages: Mapping[str, Record], now: str) -> list[str]:
    problems = []
    for name, days in sorted(entry["datasets"].items()):
        found = vintages.get(name)
        if found is None:
            problems.append(f"evidence_age_unknown:{name}")
            continue
        need_keys(found, "vintage", ("digest", "as_of"))
        need_str(found["digest"], "dataset_digest", HEX64)
        age = when(now) - when(found["as_of"])
        if age < timedelta(0):
            problems.append(f"evidence_from_the_future:{name}")
        elif age > timedelta(days=days):
            problems.append(f"evidence_stale:{name}")
        if asked["pins"].get(name, found["digest"]) != found["digest"]:
            problems.append(f"evidence_changed:{name}")
    problems += [f"evidence_not_used:{name}" for name in sorted(set(asked["pins"]) - set(entry["datasets"]))]
    return problems


def _conflicts(entry: Record, asked: Record, also: Sequence[Record], figure_scope: Sequence[Record]) -> list[str]:
    """Where the words of the question say something else than what the engine would be given."""
    query, needs = asked["query"], entry["needs"]
    signed = [
        n
        for own in (entry, *figure_scope)
        for n, spec in own["inputs"].items()
        if spec.get("minimum", {"amount": "0"})["amount"].startswith("-")
    ]
    inputs = asked["inputs"]
    text = readable(asked["text"])
    return consistency.conflicts(
        text,
        period=query["period"] if "period" in needs else None,
        currency=query["currency"] if "currency" in needs else None,
        inputs=inputs,
        signed=signed,
        calculates=entry["kind"] in ("calculation", "scenario", "specialist"),
        other_periods=[item["query"]["period"] for item in also],
    )


def view(entry: Record) -> Record:
    """What a router may see of an operation: no engine, no dataset, no limit."""
    return {name: entry[name] for name in ("operation", "kind", "description", "words", "examples")}


def route(
    asked: Record,
    *,
    router: Router,
    catalogue: Record,
    grants: Grants,
    vintages: Mapping[str, Record],
    now: str,
    expires_at: str,
    proposed_by: str,
    also: Sequence[Record] = (),
) -> Record:
    """One question in, one sealed route out: `proposed`, `clarify` or `abstained`. Malformed input is a refusal.

    `also` are the same question about other subjects, which the caller routes too."""
    return _route(
        asked,
        router=router,
        catalogue=catalogue,
        grants=grants,
        vintages=vintages,
        now=now,
        expires_at=expires_at,
        proposed_by=proposed_by,
        also=also,
    )


def _route(
    asked: Record,
    *,
    router: Router,
    catalogue: Record,
    grants: Grants,
    vintages: Mapping[str, Record],
    now: str,
    expires_at: str,
    proposed_by: str,
    also: Sequence[Record] = (),
    selected_entries: Sequence[Record] = (),
    selected_inputs: Record | None = None,
) -> Record:
    validate_question(asked)
    validate_catalogue(catalogue)
    need_str(proposed_by, "proposed_by", LABEL)
    if when(expires_at) <= when(now):
        raise Refusal("proposal_window_invalid")
    entries = {e["operation"]: e for e in catalogue["entries"] if permitted(e, asked, grants)}

    def answer(state: str, vote: Vote | None, reasons: Sequence[str] = (), **more: Any) -> Record:
        entry = entries.get(vote.choice) if vote else None
        body = {
            "schema": ROUTE_SCHEMA,
            "at": now,
            "state": state,
            "kind": entry["kind"] if entry and state != "abstained" else None,
            "operation": entry["operation"] if entry else None,
            "reasons": list(reasons),
            "missing": [],
            "conflicts": [],
            "candidates": [],
            "proposal": None,
            "inputs": {},
            "vintages": {},
            "router": {"name": router.name, "evidence_class": router.evidence_class, "why": vote.why if vote else None},
            "question_digest": digest(QUESTION_SCHEMA, asked),
            "catalogue_digest": digest(CATALOGUE_SCHEMA, catalogue),
            "executed": False,
            "authoritative": False,
        }
        return seal({**body, **more})

    if not entries:
        return answer("abstained", None, ["nothing_permitted"])
    text = readable(asked["text"])
    if intent.has_mixed_script_token(text):
        return answer("clarify", Vote(CLARIFY, "mixed_script_token"), missing=["intent"])
    if intent.asks_for_an_act(text):
        return answer("abstained", Vote(ABSTAIN, "act_requested"), ["not_supported"])
    non_financial = intent.non_financial_goal(text)
    if non_financial == "unrelated":
        return answer("abstained", Vote(ABSTAIN, "non_financial_goal"), ["not_supported"])
    if non_financial == "mixed":
        return answer("clarify", Vote(CLARIFY, "mixed_goals"), missing=["intent"])
    try:
        vote = router.vote(text, [view(entries[name]) for name in sorted(entries)])
    except Refusal as refusal:
        return answer("abstained", None, [f"router_failed:{refusal.reason}"])
    if vote.choice == ABSTAIN:
        return answer("abstained", vote, ["not_supported"])
    if vote.choice == CLARIFY:
        return answer(
            "clarify", vote, missing=["intent"], candidates=sorted(set(vote.suggest) & set(entries)) or sorted(entries)
        )
    entry = entries.get(vote.choice)
    if entry is None:
        return answer("abstained", vote, ["choice_not_offered"])
    problems = _input_problems(entry, asked) + _data_problems(entry, asked, vintages, now)
    if entry["kind"] != "model_discovery" and consistency.other_version(
        text, entry["engine_version"], specialist=entry["specialist_version"]
    ):
        problems.append("version_not_offered")
    if entry["kind"] != "model_discovery" and consistency.other_model(text, entry["specialist"]):
        problems.append("model_not_offered")
    if problems:
        return answer("abstained", vote, problems)
    scoped = {**asked, "inputs": selected_inputs} if selected_inputs is not None else asked
    missing, conflicts = _missing(entry, asked), _conflicts(entry, scoped, also, selected_entries)
    goal = intent.ambiguous_goal(text, entry["kind"], entry["operation"])
    if goal and all(intent.ambiguous_goal(text, item["kind"], item["operation"]) for item in selected_entries):
        conflicts = sorted({*conflicts, goal})
    if (
        not conflicts
        and entry["kind"] in ("calculation", "scenario")
        and intent.unbound_condition(
            text, entry["kind"], explicit_figures=bool(consistency.stated(text)), has_inputs=bool(scoped["inputs"])
        )
    ):
        conflicts = sorted({*conflicts, "condition_not_bound"})
    if missing or conflicts:
        return answer("clarify", vote, missing=missing, conflicts=conflicts, candidates=[entry["operation"]])
    proposal = {
        "contract": PROPOSAL_CONTRACT,
        "query": asked["query"]["id"],
        "specialist": entry["specialist"],
        "specialistVersion": entry["specialist_version"],
        "engine": entry["engine"],
        "engineVersion": entry["engine_version"],
        "operation": entry["operation"],
        "datasets": sorted(entry["datasets"]),
        "limits": dict(entry["limits"]),
        "expiresAt": expires_at,
        "proposedBy": proposed_by,
    }
    return answer(
        "proposed",
        vote,
        proposal=proposal,
        inputs={name: dict(asked["inputs"][name]) for name in sorted(asked["inputs"])},
        vintages={name: vintages[name]["digest"] for name in sorted(entry["datasets"])},
    )


# A draft without figures

_SLOT = re.compile(r"\{\{([a-z][a-z0-9_]{0,47})\}\}")
# Words that turn a figure round. "Not less than" and the like say something else about it than the engine did.
_TURNED = re.compile(
    r"\b(?:minus|negative|negated|plus|times|inverse|opposite|reciprocal|less|more|fewer|under|over|below|above|nearly|almost"
    r"|about|around|roughly|approximately|not|no|never|without)\s+(?:\w+\s+){0,2}\{\{",
    re.IGNORECASE,
)
_CLAIMS = re.compile(r"\b(?:validated|verified|qualified|guaranteed|audited|certified)\b", re.IGNORECASE)


def output_digest(values: Record) -> str:
    return digest("gefi.model.engine-output.v1", values)


def fill(draft: str, output: Record, *, period: str | None = None, currency: str | None = None) -> str:
    """Put the engine's figures into a draft written by a model. `output` is {digest, values: {name: {amount, unit}}}.

    The draft names figures as `{{name}}`. It may hold no digit, no number word and no claim of validation, so the
    model cannot state or rescale a result. A sign or a word that turns a figure round is refused beside it. A sentence
    can still mislead without any of these, so a person has to read it. The period of the question may be named.
    `currency` is that of the question: money in another one is refused."""
    need_keys(output, "engine_output", ("digest", "values"))
    if output["digest"] != output_digest(output["values"]):
        raise Refusal("engine_output_changed")
    names = _SLOT.findall(draft)
    rest = _SLOT.sub(" ", draft)
    if "{{" in rest or "}}" in rest:
        raise Refusal("draft_slot_malformed")
    if not names:
        raise Refusal("draft_without_figure")
    if period is not None:
        rest = rest.replace(period, " ")
    if any(c.isnumeric() for c in rest) or WORDS.search(rest):
        raise Refusal("draft_states_a_number")
    if _CLAIMS.search(rest):
        raise Refusal("draft_claims_validation")
    # A sign or a scale beside a slot would change the value: "-{{x}}", "{{x}}%", "{{x}}m".
    if re.search(
        r"[-+\u2010-\u2015\u2212\ufe58\ufe63\uff0d~<>\u2264\u2265(]\s*\{\{|\}\}\s*(?:%|\u2030|[kKmMbB](?![A-Za-z])|bn\b|mn\b|[)*/^x\u00d7])",
        draft,
    ) or _TURNED.search(draft):
        raise Refusal("draft_changes_a_figure")
    for name in names:
        if name not in output["values"]:
            raise Refusal("draft_figure_unknown")
    for item in output["values"].values():
        unit = need_keys(item, "engine_value", ("amount", "unit"))["unit"]
        if currency is not None and unit in consistency.MINOR_DIGITS and unit != currency:
            raise Refusal("engine_currency_differs")

    def place(found: re.Match[str]) -> str:
        item = need_keys(output["values"][found[1]], "engine_value", ("amount", "unit"))
        return f"{need_str(item['amount'], 'engine_amount', AMOUNT)} {need_str(item['unit'], 'engine_unit')}"

    return _SLOT.sub(place, draft)
