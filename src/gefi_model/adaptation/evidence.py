"""Turn a measured comparison table into candidates for the portfolio decision (issue #47).

The runtime's table (`gefi.model.domain-comparison.v1`) is read as a document. It counts families and names no plan,
evaluator, exposure or memory. An evaluator states those in a supplement that is bound to the digest of the table.
Whatever neither of them says stays unknown and is named as a gap. No number is filled in.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, comb, floor
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.adaptation.contracts import Bps, PairedResult, sign_test
from gefi_model.adaptation.portfolio import APPROACHES, DOMAINS, Candidate, Domain, Effort
from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts.common import Code, Contract, Count, Digest, Identifier, Integration, Model, Timestamp
from gefi_model.knowledge.policy import require

TABLE = "gefi.model.domain-comparison.v1"
SHARED_ALPHA = Fraction(1, 20)
_STEP = Fraction(1, 10_000)


class DomainNotes(Model):
    """What an evaluator measured in one domain beside the counts of the table. Null means not measured."""

    protected_losses: Count | None
    over_budget: Count | None
    control_tokens: Count | None
    candidate_tokens: Count | None
    effort: Effort | None


class ArmNotes(Model):
    author: Identifier
    shared_families: Count | None = Field(description="Families used both to build it and to test it.")
    security_problems: tuple[Code, ...] | None = Field(description="Null when nobody reviewed its security.")
    domains: dict[Domain, DomainNotes]


class ComparisonSupplement(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.comparison-supplement.v1"
    contract: Literal["gefi.model.comparison-supplement.v1"] = "gefi.model.comparison-supplement.v1"

    table_sha256: Digest
    evaluator: Identifier
    plan_sha256: Digest | None = Field(description="Of the plan that was fixed before the results. Null without one.")
    minimum_gain_bps: Bps | None = Field(description="From that plan.")
    arms: Annotated[dict[Identifier, ArmNotes], Field(min_length=1, max_length=32)]
    expires_at: Timestamp
    integration: Integration

    @model_validator(mode="after")
    def _planned(self) -> Self:
        if (self.plan_sha256 is None) != (self.minimum_gain_bps is None):
            raise ValueError("the smallest useful gain comes from the plan")
        return self


Rights = Callable[[str], Iterable[str]]
"""What the owner of rights and sources reports now for one manifest digest."""


@dataclass(frozen=True)
class Evidence:
    baseline: Candidate
    candidates: tuple[Candidate, ...]
    gaps: Mapping[str, tuple[str, ...]]
    """For each arm, `<domain or arm>:<reason>`. An arm without gaps can still be refused by the decision."""


def _tail(families: int, at_least: int, rate: Fraction) -> Fraction:
    """The chance of at least this many successes."""
    top, bottom = rate.numerator, rate.denominator
    ways = sum(comb(families, k) * top**k * (bottom - top) ** (families - k) for k in range(at_least, families + 1))
    return Fraction(ways, bottom**families)


def rate_bounds(count: int, families: int, error: Fraction) -> tuple[Fraction, Fraction]:
    """Exact (Clopper-Pearson) bounds of a rate, widened to whole basis points. `error` is shared by both sides."""
    require(0 <= count <= families and families, "counts_impossible")

    def lower(successes: int) -> Fraction:
        """The largest whole basis point that the count still rules out from below."""
        low, high = 0, 10_000
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if _tail(families, successes, middle * _STEP) <= error / 2 else (low, middle)
        return low * _STEP

    return (lower(count) if count else Fraction(0)), (1 - lower(families - count) if count < families else Fraction(1))


def gain_interval(better: int, worse: int, families: int, error: Fraction) -> tuple[int, int]:
    """Bounds in basis points for the share of families that improve minus the share that get worse.

    It joins two exact intervals with half of the error each, so it is wider than need be and never too narrow.
    """
    up, down = rate_bounds(better, families, error / 2), rate_bounds(worse, families, error / 2)
    return floor((up[0] - down[1]) * 10_000), ceil((up[1] - down[0]) * 10_000)


def _checked(table: Mapping[str, Any]) -> Fraction:
    """The table is whole, and its verdicts follow from its counts. Returns the error rate of each comparison."""
    require(table.get("schema") == TABLE, "table_unknown")
    body = {k: v for k, v in table.items() if k != "digest"}
    sealed = sha256_hex(TABLE.encode() + b"\0" + canonical_bytes(body))
    require(sealed == table.get("digest"), "table_altered")
    try:
        alpha = Fraction(*table["alpha"])
        arms, control = table["arms"], table["control"]
        others = set(arms) - {control}
        require(control in arms and set(table["table"]) == others and others, "table_malformed")
        ran = [row["domains"] for row in table["table"].values() if row["domains"]]
        # The error rate covers every comparison that was planned, also those that never ran.
        shares = len(others) * max((len(d) for d in ran), default=1)
        require(0 < alpha <= SHARED_ALPHA / shares, "table_error_rate_not_shared")
        for name in others:
            row, arm = table["table"][name], arms[name]
            require(arm["approach"] in APPROACHES and set(row["domains"]) <= set(DOMAINS), "table_malformed")
            require(bool(row["domains"]) == (arm["unavailable"] is None), "table_malformed")
            for cell in row["domains"].values():
                counts = [cell[k] for k in ("families", "cases", "answered", "accepted", "newly_unsafe")]
                gained, lost = cell["families_better"], cell["families_worse"]
                require(all(type(c) is int and c >= 0 for c in (*counts, gained, lost)), "table_malformed")
                families, cases, answered, accepted, unsafe = counts
                possible = families <= cases and max(accepted, unsafe) <= answered <= cases
                require(possible and gained + lost <= families, "counts_impossible")
                p = sign_test(gained, lost)
                stated = (Fraction(*cell["p"]), cell["improves"], cell["harmed"])
                require(stated == (p, gained > lost and p <= alpha, lost > gained), "table_verdict_wrong")
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        require(False, "table_malformed")
        raise
    return alpha


def read_table(table: Mapping[str, Any], notes: ComparisonSupplement, rights: Rights) -> Evidence:
    """One candidate for each arm that ran. An arm that did not run is only a gap."""
    alpha = _checked(table)
    require(notes.table_sha256 == table["digest"], "supplement_of_other_table")
    control = table["control"]
    require(table["arms"][control]["approach"] == "deterministic_lookup", "baseline_not_deterministic")
    require(set(notes.arms) <= set(table["arms"]), "supplement_names_unknown_arm")
    gaps: dict[str, list[str]] = {name: [] for name in sorted(table["arms"])}
    made: dict[str, Candidate] = {}
    for name, arm in sorted(table["arms"].items()):
        if arm["unavailable"] is not None:
            gaps[name].append(f"arm:{arm['unavailable']}")
            continue
        mine = notes.arms.get(name)
        if mine is None:
            gaps[name].append("arm:supplement_missing")
            continue
        made[name] = _candidate(table, name, mine, notes, alpha, rights, gaps[name])
    require(control in made, "baseline_not_described")
    others = tuple(c for name, c in made.items() if name != control)
    return Evidence(made[control], others, {n: tuple(g) for n, g in gaps.items() if g})


def _candidate(
    table: Mapping[str, Any],
    name: str,
    mine: ArmNotes,
    notes: ComparisonSupplement,
    alpha: Fraction,
    rights: Rights,
    gaps: list[str],
) -> Candidate:
    arm, is_control = table["arms"][name], name == table["control"]
    row = {} if is_control else table["table"][name]
    real = arm["evidence_class"] == "measured" and notes.integration is Integration.INTEGRATED
    integration = Integration.INTEGRATED if real else Integration.MOCK
    problems = [*rights(arm["identity"])]
    if mine.security_problems is None:
        problems.append("security_not_reviewed")
    problems += mine.security_problems or ()
    if mine.shared_families is None:
        problems.append("exposure_not_checked")
    if arm["approach"] == "specialist_adapter" and not arm["training_rights"]:
        problems.append("training_rights_unverified")
    results: dict[Domain, PairedResult] = {}
    for domain, cell in row.get("domains", {}).items():
        given = _paired(table, name, domain, cell, mine.domains.get(domain), notes, alpha, integration)
        if isinstance(given, PairedResult):
            results[domain] = given
        else:
            gaps += [f"{domain}:{reason}" for reason in given]
    totals = table["control_totals"] if is_control else row["totals"]
    return Candidate(
        approach=arm["approach"],
        manifest_digest=arm["identity"],
        author=mine.author,
        evaluator=notes.evaluator,
        results=results,
        effort=_efforts(mine, row.get("domains", {}), totals, gaps),
        shared_families=mine.shared_families or 0,
        source_problems=tuple(dict.fromkeys(problems)),
        evidence_expires_at=notes.expires_at,
        integration=integration,
    )


def _efforts(
    mine: ArmNotes, cells: Mapping[str, Any], totals: Mapping[str, Any], gaps: list[str]
) -> dict[Domain, Effort]:
    """The efforts of the supplement, unless they contradict the table. A sum is never split among the domains."""
    found = {d: n.effort for d, n in mine.domains.items() if n.effort is not None}
    for domain in DOMAINS:
        if domain not in found:
            gaps.append(f"{domain}:effort_not_measured")
    wrong = any(found[d].accepted_tasks != cells[d]["accepted"] for d in found if d in cells)
    wrong = wrong or any(found[d].attempts < cells[d]["answered"] for d in found if d in cells)
    if set(found) == set(DOMAINS):
        spent = [e.machine_microusd for e in found.values()]
        known = totals["microusd"] is not None and None not in spent
        # More may be spent than the table shows, because it does not count a retry. Less is a contradiction.
        wrong = wrong or (known and sum(s or 0 for s in spent) < totals["microusd"])
        wrong = wrong or sum(e.accepted_tasks for e in found.values()) != totals["accepted"]
    if wrong:
        gaps.append("arm:effort_contradicts_table")
        return {}
    return found


def _paired(
    table: Mapping[str, Any],
    name: str,
    domain: Domain,
    cell: Mapping[str, Any],
    note: DomainNotes | None,
    notes: ComparisonSupplement,
    alpha: Fraction,
    integration: Integration,
) -> PairedResult | list[str]:
    """A paired result, or every reason why the numbers do not give one."""
    missing = [] if notes.plan_sha256 else ["plan_not_registered"]
    if cell["cases"] != cell["families"]:
        missing.append("gain_not_derivable")  # With variants, the counts of families do not give the size of a gain.
    if note is None:
        return [*missing, "domain_not_described"]
    parts = ("protected_losses", "over_budget", "control_tokens", "candidate_tokens")
    missing += [f"{part}_not_measured" for part in parts if getattr(note, part) is None]
    if missing:
        return missing
    better, worse, families = cell["families_better"], cell["families_worse"], cell["families"]
    low, high = gain_interval(better, worse, families, alpha)
    elsewhere = table["table"][name]["domains"]
    numbers: dict[str, Any] = {
        "comparison": f"{name}:{domain}"[:128],
        "plan_digest": notes.plan_sha256,
        "control": table["arms"][table["control"]]["identity"],
        "candidate": table["arms"][name]["identity"],
        "tasks": cell["cases"],
        "families": families,
        "missing_pairs": cell["cases"] - cell["answered"],
        "families_better": better,
        "families_worse": worse,
        "gain_bps": floor(Fraction(better - worse, families) * 10_000),
        "interval_low_bps": low,
        "interval_high_bps": high,
        "p_ppm": ceil(sign_test(better, worse) * 1_000_000),
        "alpha_ppm": floor(alpha * 1_000_000),
        "minimum_gain_bps": notes.minimum_gain_bps,
        "slices_worse": tuple(sorted(d for d, c in elsewhere.items() if c["harmed"])),
        "safety_violations": cell["newly_unsafe"],
        "integration": integration,
        **{part: getattr(note, part) for part in parts},
    }
    disposition, reasons = PairedResult.verdict(numbers)
    return PairedResult(**numbers, disposition=disposition, reasons=reasons)
