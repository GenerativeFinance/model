"""Bounded multi-clause financial planning using the existing supervised finance proposal contract."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    check_seal,
    digest,
    need_int,
    need_keys,
    need_str,
    seal,
    when,
)
from gefi_model.routing import consistency, finance, finance_plan, intent
from gefi_model.routing import institutional_language as language
from gefi_model.routing.figures import readable
from gefi_model.routing.finance import ABSTAIN, CLARIFY, Grants

SCHEMA = "gefi.model.institutional-finance-plan.v1"
_CLARIFICATIONS = {
    "scope": "Which exact entity, reporting period and currency should the operation use?",
    "relative_period": "Which exact reporting period do you mean?",
    "currency": "Which single reporting currency should the plan use?",
    "competing_interpretations": "Which operation or assumption do you want to use?",
    "dependent_steps": "Which independently specified inputs should each operation use?",
    "metric_unresolved": "Which financial metric and operation do you mean?",
    "rate_observation_or_scenario": "Do you want an observed rate or a rate shock with an explicit assumption?",
    "research_or_calculation": "Do you want supporting research or a specific calculation?",
    "spelling_unresolved": "Can you confirm the intended financial term or operation?",
    "words_not_understood": "Can you restate the intended operation and any material assumptions?",
    "comparison_scope": "Which subjects or periods should the comparison use?",
    "figures": "Which exact value, unit and financial assumption should the operation use?",
    "duplicate_operation": "Can you distinguish the repeated operations and their inputs?",
}


def plan(
    questions: Sequence[Record],
    *,
    catalogue: Record,
    grants: Grants,
    vintages: Mapping[str, Record],
    now: str,
    expires_at: str,
    proposed_by: str,
    budget: Mapping[str, int],
) -> Record:
    """Route explicit independent clauses, in order. Evidence prose and model output have no input channel here."""
    if len(questions) > finance_plan.MAX_PARTS:
        raise Refusal("plan_too_large")
    asked = [finance.validate_question(question) for question in questions]
    finance_plan._same_request(asked)
    need_str(proposed_by, "proposed_by", finance.LABEL)
    if when(expires_at) <= when(now):
        raise Refusal("proposal_window_invalid")
    entries = finance.validate_catalogue(catalogue)["entries"]
    for value in need_keys(budget, "plan_budget", finance_plan.LIMITS).values():
        need_int(value, "plan_budget", 0)
    text = readable(asked[0]["text"])
    tags = language.metrics(text)
    roots = [digest(finance.QUESTION_SCHEMA, item) for item in asked]
    catalogue_digest = digest(finance.CATALOGUE_SCHEMA, catalogue)

    def finish(state: str, reason: str | None = None, **extra: Any) -> Record:
        return seal(
            {
                "schema": SCHEMA,
                "state": state,
                "at": now,
                "questions": roots,
                "catalogue_digest": catalogue_digest,
                "metrics": list(tags),
                "budget": dict(budget),
                "reason": reason,
                "clarification": _CLARIFICATIONS.get(reason or "", _CLARIFICATIONS["metric_unresolved"])
                if state == "clarify"
                else None,
                "candidates": [],
                "missing": [],
                "conflicts": [],
                "parts": [],
                "limits": None,
                "combined_figure": None,
                "executed": False,
                "authoritative": False,
                **extra,
            }
        )

    if intent.has_mixed_script_token(text):
        return finish("clarify", "spelling_unresolved")
    if language.INSTRUCTIONS.search(text) or intent.asks_for_an_act(text) or intent.non_financial_goal(text):
        return finish("abstained", "unsupported_request")
    if language.forecasting(text):
        return finish("abstained", "forecast_unqualified")
    if language.DEPENDENT.search(text):
        return finish("clarify", "dependent_steps")
    if language.RELATIVE_PERIOD.search(text):
        return finish("clarify", "relative_period", missing=["period"])
    if re.search(r"\bor\b", text, re.IGNORECASE):
        return finish("clarify", "competing_interpretations")
    clauses = language.CLAUSES.split(text)
    count = len(asked) * len(clauses)
    if count > min(finance_plan.MAX_PARTS, budget["calls"]):
        return finish("abstained", "plan_call_budget_exceeded")
    if not clauses[0] or any(not language.SECOND_CLAUSE.match(clause) for clause in clauses[1:]):
        return finish("clarify", "competing_interpretations")
    offered = {entry["operation"]: entry for entry in entries if finance.permitted(entry, asked[0], grants)}
    if not offered:
        return finish("abstained", "nothing_permitted")
    chosen = []
    summaries = [finance.view(entry) for entry in offered.values()]
    for clause in clauses:
        if len(asked) == 1 and language.COMPARISON.search(clause):
            return finish("clarify", "comparison_scope")
        vote = language.choose(clause, summaries)
        if vote.choice in (ABSTAIN, CLARIFY):
            return finish("abstained" if vote.choice == ABSTAIN else "clarify", vote.why, candidates=list(vote.suggest))
        chosen.append(offered[vote.choice])
    if len({entry["operation"] for entry in chosen}) != len(chosen):
        return finish("clarify", "duplicate_operation")
    if any("currency" in entry["needs"] for entry in chosen):
        held = {item["query"]["currency"] for item in asked} - {None}
        stated = consistency.currencies(text)
        if len(held) > 1 or (stated and not set.intersection(*(set(codes) for codes in stated))):
            return finish("clarify", "currency", conflicts=["currency"])
    fields = [name for entry in chosen for name in entry["inputs"]]
    datasets = {name for entry in chosen for name in entry["datasets"]}
    for item in asked:
        if set(item["inputs"]) - set(fields) or set(item["pins"]) - datasets:
            return finish("abstained", "input_or_evidence_not_selected")
        if any(fields.count(name) != 1 for name in item["inputs"]):
            return finish("clarify", "figures", conflicts=["figure_binding_ambiguous"])
    reserved = {name: len(asked) * sum(entry["limits"][name] for entry in chosen) for name in finance_plan.LIMITS}
    if any(reserved[name] > budget[name] for name in reserved):
        return finish("abstained", "plan_budget_exceeded")

    parts: list[Record] = []
    for clause, entry in zip(clauses, chosen, strict=True):
        sha = hashlib.sha256(clause.encode()).hexdigest()
        selected = [
            finance.question(
                {**item["query"], "textDigest": sha},
                clause,
                inputs={name: value for name, value in item["inputs"].items() if name in entry["inputs"]},
                pins={name: value for name, value in item["pins"].items() if name in entry["datasets"]},
            )
            for item in asked
        ]
        checked = finance_plan.plan(
            selected,
            router=finance_plan._Chosen("institutional_clause", entry["operation"]),
            catalogue=catalogue,
            grants=grants,
            vintages=vintages,
            now=now,
            expires_at=expires_at,
            proposed_by=proposed_by,
            budget=budget,
        )
        if checked["state"] == "clarify":
            conflicts, missing = checked["conflicts"], checked["missing"]
            reason = (
                "currency"
                if "currency" in conflicts
                else "figures"
                if conflicts or set(missing) - set(finance.SCOPE)
                else "scope"
            )
            return finish("clarify", reason, missing=missing, conflicts=conflicts, candidates=checked["candidates"])
        if checked["state"] != "proposed":
            return finish("abstained", next(iter(checked["reasons"]), "operation_unavailable"))
        for part in checked["parts"]:
            parts.append(
                {**part, "part": f"p{len(parts) + 1}", "clause_sha256": sha, "clause_plan_digest": checked["digest"]}
            )
    return finish("proposed", parts=parts, limits=reserved)


def fill(draft: str, planned: Record, outputs: Mapping[str, Record], *, currency: str | None = None) -> str:
    """Render exact values from every part of a sealed institutional proposal for human review."""
    checked = check_seal(planned, SCHEMA)
    if language.INSTRUCTIONS.search(readable(draft)):
        raise Refusal("draft_contains_instruction")
    return finance_plan.fill(draft, checked, outputs, currency=currency)
