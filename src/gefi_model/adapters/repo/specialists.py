"""Every financial model the product repository defines, mapped to the code, contracts and evaluations it names.

The product owns these records. This module only joins them at one commit and checks what can be checked: that each
file exists and still has the digest the record states. It grants nothing. A model in the map is not approved, a
passed experiment is a statement of the product's own register, and rights to sources are Session 5's decision (#35).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

from gefi_model.adapters.repo.query import Index, QueryError

CATALOGUE = "platform/packages/schemas/src/domain/catalogue.v1.json"
DEFINITIONS = "platform/apps/web/src/lib/m8/catalogue-definitions.json"
SOURCE = "platform/ci/catalogue-source.json"
REGISTER = "platform/docs/financial/model-evidence-register.json"
PLANS = "platform/ci/financial-owner-reference-plans.json"
DECLARATIONS = "platform/services/quant-engine/declarations/"
ENGINE = "platform/services/quant-engine/"
_SHA = re.compile(r"[0-9a-f]{64}")


class Records:
    """JSON records of one commit, each read once, with the digest of the bytes that were read."""

    def __init__(self, index: Index) -> None:
        self.index, self.tree = index, index.git.ls_tree(index.commit)
        self._seen: dict[str, tuple[Any, str]] = {}

    def digest(self, path: str) -> str | None:
        if path not in self.tree:
            return None
        return hashlib.sha256(self.index.git.blobs([self.tree[path][1]])[self.tree[path][1]]).hexdigest()

    def load(self, path: str) -> Any:
        if path not in self._seen:
            if path not in self.tree:
                raise QueryError("model_record_missing", path)
            data = self.index.git.blobs([self.tree[path][1]])[self.tree[path][1]]
            try:
                self._seen[path] = (json.loads(data), hashlib.sha256(data).hexdigest())
            except ValueError as error:
                raise QueryError("model_record_unreadable", path) from error
        return self._seen[path][0]

    def optional(self, path: str) -> Any:
        return self.load(path) if path in self.tree else None

    def cite(self, path: str) -> dict[str, Any]:
        self.load(path)
        return {"path": path, "blob": self.tree[path][1], "sha256": self._seen[path][1]}

    def file(self, path: object, stated: object = None) -> dict[str, Any] | None:
        """A named file with its place. `check` says whether the record's digest still fits, or that it gives none."""
        if not isinstance(path, str) or not path:
            return None
        place = next((p for p in (path, f"platform/{path}", ENGINE + path) if p in self.tree), None)
        if place is None:
            return {"path": path, "check": "missing"}
        if not isinstance(stated, str) or not _SHA.fullmatch(stated):
            return {"path": place, "check": "no_digest_stated"}
        return {"path": place, "check": "same" if self.digest(place) == stated else "differs"}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _schema(value: Any) -> dict[str, Any] | None:
    """The shape of a contract without its prose: what is needed, and which alternatives it has."""
    if not isinstance(value, dict):
        return None
    shapes = [value, *(_rows(value.get("oneOf")) or _rows(value.get("anyOf")))]
    fields = sorted({name for s in shapes for name in (s.get("properties") or {})})
    needed = [set(s.get("required") or []) for s in shapes if s.get("properties")]
    return {
        "sha256": hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "fields": fields,
        "required": sorted(set.intersection(*needed)) if needed else [],
        "alternatives": max(0, len(shapes) - 1),
    }


def _version(records: Records, row: dict[str, Any]) -> dict[str, Any]:
    path = DECLARATIONS + str(row.get("file"))
    out: dict[str, Any] = {"version": row.get("version"), "declaration": records.file(path, row.get("sha256"))}
    if path not in records.tree:
        return out
    value = records.load(path)
    producer = value.get("producer")
    beside = records.optional(f"{DECLARATIONS}accountability/{row.get('file')}") or {}
    if isinstance(producer, dict):
        module = records.file(producer.get("path"), producer.get("sha256"))
        parts = [records.file(d.get("path"), d.get("sha256")) for d in _rows(producer.get("dependencies"))]
        entry = producer.get("entry")
    else:  # the older form names its entry point and lists its files
        files = [records.file(d.get("path"), d.get("sha256")) for d in _rows(value.get("implementation"))]
        module, parts, entry = (files[0] if files else None), files[1:], producer
    evidence = [
        {"kind": kind, **found}
        for kind, item in sorted(
            (value.get("evidence") or {}).items() if isinstance(value.get("evidence"), dict) else []
        )
        if isinstance(item, dict) and (found := records.file(item.get("path"), item.get("sha256")))
    ]
    need = value.get("dataRequirement", beside.get("dataRequirement"))
    return {
        **out,
        "entry": entry,
        "module": module,
        "dependencies": [p for p in parts if p],
        "capability": value.get("capability"),
        "input": _schema(value.get("inputSchema")),
        "output": _schema(value.get("outputSchema")),
        "evidence": evidence,
        "data_requirement": need if isinstance(need, str) else "stated" if need else "not_stated",
        "owner": _owner(value.get("owner", beside.get("owner"))),
        "limitations": len(value.get("limitations") or []),
    }


def _owner(value: object) -> str | None:
    return value if isinstance(value, str) and value and not value.lower().startswith("unassigned") else None


def _tests(index: Index, versions: Iterable[dict[str, Any]]) -> list[str]:
    """Test files that import a module of the model, by resolved import."""
    found: set[str] = set()
    for version in versions:
        module = version.get("module")
        if module and module["check"] != "missing":
            rows = index.db.execute(
                "SELECT DISTINCT e.src FROM edges e JOIN files f ON f.path=e.src WHERE e.dst=? AND f.test=1 "
                "AND e.status='resolved' AND e.kind IN ('import','require','dynamic-import','call')",
                (module["path"],),
            )
            found |= {r[0] for r in rows}
    return sorted(found)


def specialists(index: Index, only: str | None = None) -> dict[str, Any]:
    """The map. `gaps` lists what the product does not state; nothing is filled in from a similar model."""
    records = Records(index)
    catalogue = _definitions(records)
    register = {r.get("definitionId"): (n, r) for n, r in enumerate(_rows(records.load(REGISTER).get("models")))}
    plans = {p.get("id"): p for p in _rows(records.optional(PLANS))}
    models = []
    for number, row in enumerate(catalogue):
        if only and only not in (row["id"], row.get("experimentId"), row.get("slug")):
            continue
        place, state = register.get(row["id"], (None, {}))
        versions = [_version(records, v) for v in _rows(state.get("declaredVersions"))]
        page = f"_models/{row.get('slug')}.md"
        gaps = []
        if place is None:
            gaps.append("not_in_evidence_register")
        if not versions:
            gaps.append("no_declared_version")
        if not state.get("experiment"):
            gaps.append("no_experiment")
        if _owner(state.get("owner")) is None:
            gaps.append("no_owner")
        if any(v.get("data_requirement") in (None, "not_stated") for v in versions):
            gaps.append("data_requirement_not_stated")
        broken = sorted({f["path"] for v in versions for f in _files(v) if f["check"] in ("missing", "differs")})
        if broken:
            gaps.append("record_does_not_match_files")
        trial = state.get("experiment") or {}
        studies = _rows(state.get("referenceStudies"))
        models.append(
            {
                "id": row["id"], "experiment_id": row.get("experimentId"), "slug": row.get("slug"),
                "name": row.get("name"),
                "family": row.get("category"), "wing": row.get("wing"),
                "defined_in": {"path": DEFINITIONS, "pointer": f"/{number}"},
                "registered_in": {"path": REGISTER, "pointer": f"/models/{place}"} if place is not None else None,
                "page": page if page in records.tree else None,
                "versions": versions,
                "tests": _tests(index, versions),
                "evaluation": {
                    "state": state.get("evidenceState", "unknown"),
                    "experiment": trial.get("status"),
                    "protocol_sha256": trial.get("protocolSha256"),
                    "reference_studies": [
                        {"id": s.get("studyId"), "status": s.get("status")} for s in studies
                    ],
                    "reference_plans": [
                        {"id": p, "producer": (plans.get(p) or {}).get("producer")}
                        for p in state.get("referencePlans") or []
                    ],
                    "registered_studies": [
                        {
                            "id": s.get("studyId"), "protocol_sha256": s.get("protocolSha256"),
                            "outcome": (s.get("outcome") or {}).get("recordedStatus", "unread"),
                        }
                        for s in _rows(state.get("registeredStudies"))
                    ],
                    "disagreements": len(state.get("disagreements") or []),
                },
                "routed_versions": state.get("routedApiVersions") or [],
                "issue": state.get("issue"),
                "owner": _owner(state.get("owner")),
                "broken": broken,
                "gaps": gaps,
            }
        )  # fmt: skip
    if only and not models:
        raise QueryError("model_unknown", only)
    families: dict[str, int] = {}
    for m in models:
        families[str(m["family"])] = families.get(str(m["family"]), 0) + 1
    out = {
        "repository": index.repo,
        "commit": index.commit,
        "sources": [records.cite(p) for p in (DEFINITIONS, REGISTER, *((PLANS,) if plans else ()))],
        "standing": "records of the product repository; no approval, no rights to data",
        "families": dict(sorted(families.items())),
        "models": models,
    }
    if only is None:
        out["reconciliation"] = reconcile(records, catalogue, [r for _, r in register.values()], models)
    return out


def _definitions(records: Records) -> list[dict[str, Any]]:
    rows = [r for r in _rows(records.load(DEFINITIONS)) if isinstance(r.get("id"), str)]
    if len({r["id"] for r in rows}) != len(rows):
        raise QueryError("model_records_conflict", "the catalogue defines an id twice")
    return rows


def _files(version: dict[str, Any]) -> list[dict[str, Any]]:
    named = [
        version.get("declaration"),
        version.get("module"),
        *version.get("dependencies", []),
        *version.get("evidence", []),
    ]
    return [f for f in named if f]


# Counts that a brief reported. The product repository can confirm the first. It holds no list for the others.
REPORTED = {"originals": 92, "proposals": 168, "extensions": 140}


def reconcile(
    records: Records, catalogue: list[dict[str, Any]], register: list[dict[str, Any]], models: list[dict[str, Any]]
) -> dict[str, Any]:
    ids = {r["id"] for r in catalogue}
    listed = {r.get("definitionId") for r in register}
    source = records.optional(SOURCE) or {}
    domain = records.optional(CATALOGUE)
    shared = _ids(domain) if domain is not None else None
    declared: dict[str, str] = {}
    for path in sorted(records.tree):
        direct = path.startswith(DECLARATIONS) and path.count("/") == DECLARATIONS.count("/")
        if direct and path.endswith(".json") and not path.endswith("-example.json"):
            declared[path] = str(records.load(path).get("modelDefinitionId"))
    known = {v["declaration"]["path"] for m in models for v in m["versions"] if v.get("declaration")}
    agree = len(ids) == source.get("count") == REPORTED["originals"] and ids == listed and shared in (None, ids)
    return {
        "originals": {
            "reported": REPORTED["originals"],
            "found": len(ids),
            "status": "confirmed" if agree else "conflict",
            "basis": [p for p in (DEFINITIONS, REGISTER, SOURCE, CATALOGUE) if p in records.tree],
            "only_in_catalogue": sorted(ids - listed),
            "only_in_register": sorted(str(x) for x in listed - ids),
        },
        "proposals": _unverified("proposals"),
        "extensions": _unverified("extensions"),
        "declarations": {
            "files": len(declared),
            "without_definition": sorted(p for p, m in declared.items() if m not in ids),
            "not_in_register": sorted(set(declared) - known),
        },
    }


def _ids(value: Any) -> set[str]:
    rows = value if isinstance(value, list) else next((v for v in value.values() if isinstance(v, list)), [])
    return {str(r.get("id") or r.get("definitionId")) for r in _rows(rows)}


def _unverified(kind: str) -> dict[str, Any]:
    return {
        "reported": REPORTED[kind],
        "found": None,
        "status": "not_verifiable_here",
        "reason": "the product repository holds no list of them; the claim needs an admitted source (#35)",
    }
