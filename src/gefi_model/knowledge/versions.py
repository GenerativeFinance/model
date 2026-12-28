"""What the product's own records say about each version, joined to the catalogue by exact name (issue #35).

Session C reads the product and exports names and states (`gefi-model register --crosswalk`, issue #121, still a draft
format). This module only joins. It never guesses that two similar names mean one model, and it never turns a route, a
file or a passed experiment into an approval: a version is `recorded` or `unavailable`, and nothing here is qualified.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field, ValidationError

from gefi_model.canonical import digest, strict_loads
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model
from gefi_model.knowledge.catalogue import Catalogue, identity_key
from gefi_model.knowledge.policy import Refused, require

MAX_VERSIONS = 10_000


class States(Model):
    declared: Identifier
    routed: Identifier
    experiment: Identifier
    available: Identifier
    qualified: Literal["no_record"]
    """No file of the product records an approval. A file that claims one is refused as a whole."""


class Version(Model):
    definition_id: Identifier
    experiment_id: Identifier | None
    version: Identifier
    normalized: Identifier
    api_version: Identifier | None
    declaration_sha256: Digest | None
    ambiguous: bool
    states: States


class Crosswalk(Model):
    contract: Literal["gefi.model.register-crosswalk.draft"]
    integration: Literal["mock"] | None = None
    repository: Literal["GenerativeFinance/gefi"]
    commit: GitSha
    agreement: Identifier
    models_without_versions: tuple[Identifier, ...]
    rows: tuple[Version, ...] = Field(max_length=MAX_VERSIONS)
    rows_sha256: Digest
    standing: str = Field(max_length=500)

    @property
    def models(self) -> frozenset[str]:
        return frozenset({*self.models_without_versions, *(row.definition_id for row in self.rows)})


def read_crosswalk(raw: bytes) -> Crosswalk:
    """One export, whole or not at all. A row that is missing or changed no longer fits the digest of the rows."""
    value = strict_loads(raw)
    try:
        found = Crosswalk.model_validate(value, strict=False)
    except ValidationError:
        raise Refused("crosswalk_malformed") from None
    require(digest(value["rows"]) == found.rows_sha256, "crosswalk_digest_mismatch")
    without = found.models_without_versions
    require(len(set(without)) == len(without), "crosswalk_model_repeated")
    require(not set(without) & {row.definition_id for row in found.rows}, "crosswalk_model_repeated")
    keys = [(row.definition_id, row.version, row.declaration_sha256) for row in found.rows]
    require(len(set(keys)) == len(keys), "crosswalk_row_repeated")
    named: dict[str, set[str | None]] = defaultdict(set)
    for row in found.rows:
        named[row.definition_id].add(row.experiment_id)
    require(all(len(names) == 1 for names in named.values()), "crosswalk_names_disagree")
    return found


def evidence(crosswalk: Crosswalk) -> list[dict[str, Any]]:
    """Each version with every reason why its records do not carry it. Names stay exactly as the product has them."""
    tags = Counter(row.version for row in crosswalk.rows)
    plain = Counter(row.normalized for row in crosswalk.rows)
    alike: dict[str, set[str]] = defaultdict(set)
    shared: dict[str, set[str]] = defaultdict(set)
    for model in crosswalk.models:
        alike[identity_key(model)].add(model)
    for row in crosswalk.rows:
        if row.experiment_id:
            shared[identity_key(row.experiment_id)].add(row.definition_id)
    out = []
    for row in crosswalk.rows:
        states = row.states
        reasons = {
            "register_not_confirmed": crosswalk.agreement != "confirmed",
            "version_ambiguous": row.ambiguous or tags[row.version] > 1 or plain[row.normalized] > 1,
            "identifier_collision": len(alike[identity_key(row.definition_id)]) > 1
            or bool(row.experiment_id and len(shared[identity_key(row.experiment_id)]) > 1),
            "declaration_not_verified": states.declared != "verified" or row.declaration_sha256 is None,
            "experiment_not_passed": states.experiment != "passed",
            "files_not_complete": states.available != "yes",
        }
        why = [name for name, wrong in reasons.items() if wrong]
        out.append(
            {
                "definition_id": row.definition_id,
                "experiment_id": row.experiment_id,
                "version": row.version,
                "api_version": row.api_version,
                "declaration_sha256": row.declaration_sha256,
                "state": "unavailable" if why else "recorded",
                "reasons": why,
            }
        )
    return sorted(out, key=lambda item: (item["definition_id"], item["version"], item["declaration_sha256"] or ""))


def join(catalogue: Catalogue, crosswalk: Crosswalk) -> dict[str, dict[str, Any]]:
    """Every catalogue entry with its exact name in the product, or the reason why there is none."""
    versions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_experiment: dict[str, set[str]] = defaultdict(set)
    for item in evidence(crosswalk):
        versions[item["definition_id"]].append(item)
        if item["experiment_id"]:
            by_experiment[item["experiment_id"]].add(item["definition_id"])
    out = {}
    for model_id, entry in catalogue.entries.items():
        names = {model_id} & crosswalk.models | by_experiment.get(model_id, set())
        name = next(iter(names)) if len(names) == 1 else None
        problems = catalogue.problems(model_id)
        if entry.row.kind != "original":
            # A proposal does not become a product model by carrying the name of one.
            relation = "proposal_uses_product_name" if names else "proposal_only"
        elif not names:
            relation = "not_in_register"
        elif name is None:
            relation = "name_shared"
        elif not versions[name]:
            relation = "no_version_declared"
        else:
            relation = "versions_declared"
        joined = relation == "versions_declared"
        out[model_id] = {
            "relation": relation,
            "definition_id": name if entry.row.kind == "original" else None,
            "problems": problems,
            "versions": versions[name] if joined and name else [],
            "usable_records": joined and not problems and any(v["state"] == "recorded" for v in versions[name or ""]),
        }
    return out


def drift(old: Crosswalk, new: Crosswalk) -> dict[str, list[str]]:
    """What changed between two commits, by exact name. A version that disappeared is listed, never dropped."""

    def table(found: Crosswalk) -> dict[str, list[Version]]:
        rows: dict[str, list[Version]] = defaultdict(list)
        for row in found.rows:
            rows[f"{row.definition_id} {row.version}"].append(row)
        return rows

    was, now = table(old), table(new)
    both = sorted(was.keys() & now.keys())

    def values(rows: list[Version], part: str) -> list[str]:
        return sorted(digest(row.to_wire()[part]) for row in rows)

    def changed(part: str) -> list[str]:
        return [key for key in both if values(was[key], part) != values(now[key], part)]

    return {
        "models_added": sorted(new.models - old.models),
        "models_gone": sorted(old.models - new.models),
        "versions_added": sorted(now.keys() - was.keys()),
        "versions_gone": sorted(was.keys() - now.keys()),
        "declaration_changed": changed("declaration_sha256"),
        "experiment_name_changed": changed("experiment_id"),
        "route_changed": changed("api_version"),
        "states_changed": changed("states"),
    }


def summary(
    crosswalk: Crosswalk, joined: Mapping[str, Mapping[str, Any]] | None = None, previous: Crosswalk | None = None
) -> dict[str, Any]:
    """Counts for a public report."""
    rows = evidence(crosswalk)
    routed = [row for row in rows if row["api_version"]]
    return {
        "commit": crosswalk.commit,
        "integration": crosswalk.integration,
        "rows_sha256": crosswalk.rows_sha256,
        "models": len(crosswalk.models),
        "models_without_versions": len(crosswalk.models_without_versions),
        "versions": len(rows),
        "recorded": sum(row["state"] == "recorded" for row in rows),
        "unavailable": sum(row["state"] == "unavailable" for row in rows),
        "reasons": dict(sorted(Counter(reason for row in rows for reason in row["reasons"]).items())),
        "routed": len(routed),
        "routed_but_unavailable": sum(row["state"] == "unavailable" for row in routed),
        "qualified": 0,
        "relations": None if joined is None else dict(sorted(Counter(v["relation"] for v in joined.values()).items())),
        "with_usable_records": None if joined is None else sum(v["usable_records"] for v in joined.values()),
        "drift": None if previous is None else {k: len(v) for k, v in drift(previous, crosswalk).items()},
        "previous_commit": None if previous is None else previous.commit,
    }
