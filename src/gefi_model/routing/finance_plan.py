"""One financial question about several subjects or several calculations: `gefi.model.finance-plan.v1` (issue #39).

A plan is a list of ordinary routes. Each part passes every check of `finance.route` alone, so a plan can never do what
a single question could not. It is proposed only as a whole: a comparison with one side missing misleads.

- The host makes one envelope for each subject. The model never says which company or period is compared.
- Several calculations are used only when the person chose them. A question that fits several is asked back.
- An amount goes to the calculations that accept it. An amount that none accepts stops the plan.
- Nothing is combined. The figures of the engines stand side by side, in one currency and for periods of one length. A
  draft may not say which is higher: nobody has calculated that.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.canon import Record, Refusal, need_int, need_keys, need_str, seal
from gefi_model.routing import finance
from gefi_model.routing.finance import NAME, Grants, Router, Vote

SCHEMA = "gefi.model.finance-plan.v1"
MAX_PARTS = 8
LIMITS = ("calls", "milliseconds", "microusd")
STATES = ("proposed", "clarify", "abstained")
_COMPARES = re.compile(
    r"\b(?:than|versus|vs|best|worst|most|least|both|equal|same|exceeds?|outperforms?|leads?|lags?|beats?"
    r"|(?:high|low|great|small|larg|bigg|strong|weak|long|short|fast|slow|cheap|saf|risk|rich|poor|new|old)i?er"
    r"|(?:high|low|great|small|larg|bigg|strong|weak|long|short|fast|slow|cheap|saf|risk|rich|poor)i?est"
    r"|better|worse|more|less|fewer|rose|fell|ris(?:es|en|ing)|fall(?:s|en|ing)?|grew|grow(?:s|n|ing)?|increas\w*"
    r"|decreas\w*|improv\w*|declin\w*|deteriorat\w*)\b",
    re.IGNORECASE,
)


class _Chosen:
    """The person's own choice, in the place of a router."""

    evidence_class = "deterministic"

    def __init__(self, name: str, operation: str) -> None:
        self.name, self.operation = name, operation

    def vote(self, text: str, offered: Sequence[Record]) -> Vote:
        return Vote(self.operation, self.name)


def plan(
    questions: Sequence[Record],
    *,
    router: Router,
    catalogue: Record,
    grants: Grants,
    vintages: Mapping[str, Record],
    now: str,
    expires_at: str,
    proposed_by: str,
    operations: Sequence[str] = (),
    budget: Mapping[str, int] | None = None,
) -> Record:
    """`questions` hold the same text, one for each subject. `operations` are those that the person chose."""
    asked = [finance.validate_question(item) for item in questions]
    known = {item["operation"]: item for item in finance.validate_catalogue(catalogue)["entries"]}
    _same_request(asked)
    names = [need_str(name, "operation", NAME) for name in operations]
    if len(set(names)) != len(names):
        raise Refusal("plan_operation_duplicate")
    if len(asked) * max(1, len(names)) > MAX_PARTS:
        raise Refusal("plan_too_large")
    if budget is not None:
        for value in need_keys(budget, "plan_budget", LIMITS).values():
            need_int(value, "plan_budget", 0)
    options: Any = {
        "catalogue": catalogue,
        "grants": grants,
        "vintages": vintages,
        "now": now,
        "expires_at": expires_at,
        "proposed_by": proposed_by,
    }
    parts: list[Record] = []
    if not names:
        # One vote for all subjects: a second one could differ, and then the plan would compare unlike things.
        first = finance.route(asked[0], router=router, also=asked[1:], **options)
        if first["operation"] is None:
            parts = [first]
        else:
            chosen = _Chosen(router.name, first["operation"])
            parts = [first, *(finance.route(q, router=chosen, also=asked, **options) for q in asked[1:])]
    else:
        # What this person may not use looks like what does not exist, so nothing is learned from the answer.
        nothing: Record = {"inputs": {}, "datasets": {}}
        accepts = {
            name: known[name] if name in known and finance.permitted(known[name], asked[0], grants) else nothing
            for name in names
        }
        eligible = [entry for entry in accepts.values() if entry is not nothing]
        fields = {field for entry in eligible for field in entry["inputs"]}
        for item in asked:
            inputs = {field: value for field, value in item["inputs"].items() if field in fields}
            for name in names:
                mine = _share(item, name, accepts)
                parts.append(
                    finance._route(
                        mine,
                        router=_Chosen("person", name),
                        also=asked,
                        selected_entries=eligible,
                        selected_inputs=inputs,
                        **options,
                    )
                )
    used = [known[part["operation"]] for part in parts if part["operation"] is not None]
    reasons = sorted({reason for part in parts for reason in part["reasons"]} | set(_unlike(asked, used)))
    spent = {name: sum(entry["limits"][name] for entry in used) for name in LIMITS}
    if budget is not None:
        reasons += [f"budget_exceeded:{name}" for name in LIMITS if spent[name] > budget[name]]
    states = {part["state"] for part in parts}
    state = "abstained" if reasons or "abstained" in states else "clarify" if "clarify" in states else "proposed"
    return seal(
        {
            "schema": SCHEMA,
            "at": now,
            "state": state,
            "form": "single" if len(parts) == 1 else "comparison" if len(names) <= 1 else "several_calculations",
            "parts": [
                {
                    "part": f"p{number}",
                    "query": asked[(number - 1) // max(1, len(names))]["query"]["id"],
                    "operation": part["operation"],
                    "route_digest": part["digest"],
                    # Parts are proposed together or not at all.
                    "proposal": part["proposal"] if state == "proposed" else None,
                    "inputs": part["inputs"] if state == "proposed" else {},
                    "vintages": part["vintages"] if state == "proposed" else {},
                }
                for number, part in enumerate(parts, 1)
            ],
            "reasons": reasons,
            "missing": sorted({name for part in parts for name in part["missing"]}) if state == "clarify" else [],
            "conflicts": sorted({n for part in parts for n in part["conflicts"]}) if state == "clarify" else [],
            "candidates": sorted({n for part in parts for n in part["candidates"]}) if state == "clarify" else [],
            "limits": spent if state == "proposed" else None,
            "combined_figure": None,
            "executed": False,
            "authoritative": False,
        }
    )


def _same_request(asked: Sequence[Record]) -> None:
    if not asked:
        raise Refusal("plan_empty")
    if len({(q["query"]["project"], q["query"]["principal"], q["query"]["askedAt"], q["text"]) for q in asked}) != 1:
        raise Refusal("plan_mixes_requests")
    if len({q["query"]["id"] for q in asked}) != len(asked):
        raise Refusal("plan_query_duplicate")
    if len({(q["query"]["entity"], q["query"]["period"]) for q in asked}) != len(asked):
        raise Refusal("plan_subject_duplicate")


def _share(asked: Record, operation: str, accepts: Mapping[str, Record]) -> Record:
    """The question with what belongs to the other calculations taken out. What belongs to none stays in, so that the
    route names it as a problem."""

    def mine(kind: str, field: str) -> Record:
        elsewhere = {n for other, entry in accepts.items() if other != operation for n in entry[field]}
        own = accepts[operation][field]
        return {n: value for n, value in asked[kind].items() if n in own or n not in elsewhere}

    return {**asked, "inputs": mine("inputs", "inputs"), "pins": mine("pins", "datasets")}


def _unlike(asked: Sequence[Record], used: Sequence[Record]) -> list[str]:
    needs = {name for entry in used for name in entry["needs"]}
    found = []
    # A scope that is missing is asked for by the route. Here only stated ones are compared.
    if "currency" in needs and len({q["query"]["currency"] for q in asked} - {None}) > 1:
        found.append("currencies_differ")
    if "period" in needs and len({_length(q["query"]["period"]) for q in asked} - {None}) > 1:
        found.append("periods_not_comparable")
    return found


def _length(period: str | None) -> str | None:
    return None if period is None else "year" if len(period) == 4 else "quarter" if "Q" in period else "month"


def fill(draft: str, planned: Record, outputs: Mapping[str, Record], *, currency: str | None = None) -> str:
    """`finance.fill` for a plan. Slots are named by part, as in `{{p1_months}}`, and every part has to appear: a side
    that was left out would mislead."""
    if planned["state"] != "proposed":
        raise Refusal("plan_not_proposed")
    parts = {part["part"]: part for part in planned["parts"]}
    if set(outputs) != set(parts):
        raise Refusal("plan_output_missing")
    values: Record = {}
    units: dict[tuple[str, str], str] = {}
    for name, output in outputs.items():
        need_keys(output, "engine_output", ("digest", "values"))
        if output["digest"] != finance.output_digest(output["values"]):
            raise Refusal("engine_output_changed")
        for key, item in output["values"].items():
            unit = units.setdefault((parts[name]["operation"], key), item["unit"])
            if unit != item["unit"]:
                raise Refusal("plan_units_differ")
            values[f"{name}_{key}"] = item
    if _COMPARES.search(re.sub(r"\{\{.*?\}\}", " ", draft)):
        raise Refusal("draft_compares_figures")
    text = finance.fill(draft, {"digest": finance.output_digest(values), "values": values}, currency=currency)
    if any(f"{{{{{name}_" not in draft for name in parts):
        raise Refusal("draft_leaves_out_a_part")
    return text
