"""Model selection from pinned public GeFi records, with no execution or qualification."""

from __future__ import annotations

import json
import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Any

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import terms
from gefi_model.canonical import digest
from gefi_model.errors import GefiModelError
from gefi_model.paths import normalize_path
from gefi_model.retrieval.search import stem
from gefi_model.retrieval.untrusted import suspicion

QUESTIONS = "platform/apps/web/src/lib/site/model-example-questions.json"
RESEARCH_LINKS = "platform/apps/web/src/lib/site/model-research-links.json"
EXAMPLES = "platform/ci/model-example-inventory.json"
EXAMPLE_SCHEMA = "gefi-model-example-inventory-v1"
DOCS = "platform/docs/financial/"
TASKS = ("recorded_explanation", "contract_comparison", "method_comparison", "example_review")
_ITEMS = ("oneOf", "anyOf", "allOf")
_SKIP = frozenset(
    {"a", "an", "and", "at", "by", "did", "does", "for", "in", "is", "of", "on", "or", "the", "to", "was"}
)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_RESEARCH_ROOT = "https://github.com/GenerativeFinance/gefi/blob/main/"


def _text(value: object, size: int = 480) -> str | None:
    if isinstance(value, str) and value.strip() and not suspicion(value):
        return " ".join(value.split())[:size]
    return None


def _texts(value: Any) -> list[str]:
    return [text for item in value[:32] if (text := _text(item, 240))] if isinstance(value, list) else []


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _document(tree: register._Tree, path: str) -> Any:
    return register._json(tree.data(path), path) if path in tree.entries else None


def _cite(tree: register._Tree, path: str, **where: str | int) -> dict[str, Any]:
    return {"path": path, "sha256": tree.sha(path), **where}


def _tokens(text: str) -> set[str]:
    return {stem(w) for w in terms(_CAMEL.sub(" ", text)) if w not in _SKIP}


def _records(value: Any) -> list[dict[str, Any]]:
    return [_mapping(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _pointer(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _schema_identity(value: Any) -> Any:
    """Keep JSON number types and precision separate from ordinary strings in a schema fingerprint."""
    if isinstance(value, Decimal):
        return ["decimal", str(value)]
    if isinstance(value, list):
        return ["array", [_schema_identity(item) for item in value]]
    if isinstance(value, dict):
        return ["object", {key: _schema_identity(item) for key, item in value.items()}]
    return ["scalar", value]


def _schema(value: Any, source: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not value:
        return None
    paths: set[str] = set()
    todo: list[tuple[dict[str, Any], str, frozenset[str]]] = [(value, "", frozenset())]
    unresolved = False
    # Field paths are structural hints. Schema branches and references do not imply unconditional requirements.
    for _ in range(4096):
        if not todo:
            break
        node, parent, seen = todo.pop()
        reference = node.get("$ref")
        if isinstance(reference, str):
            target = _local_ref(value, reference)
            if target is None or reference in seen:
                unresolved = True
            else:
                todo.append((target, parent, seen | {reference}))
        for field, child in _mapping(node.get("properties")).items():
            if field and len(field) <= 120 and not suspicion(field):
                path = f"{parent}/{_pointer(field)}"
                paths.add(path)
                if isinstance(child, dict):
                    todo.append((child, path, seen))
            else:
                unresolved = True
        items = node.get("items")
        if isinstance(items, dict):
            todo.append((items, f"{parent}/*", seen))
        for branch in _ITEMS:
            todo.extend((member, parent, seen) for member in _records(node.get(branch)))
    return {
        "schema_sha256": digest(_schema_identity(value)),
        "fields": sorted(paths)[:512],
        "partial": unresolved or bool(todo) or len(paths) > 512,
        "reference": source,
    }


def _local_ref(schema: dict[str, Any], reference: str) -> dict[str, Any] | None:
    if not reference.startswith("#/"):
        return None
    node: Any = schema
    for part in reference[2:].split("/"):
        node = _mapping(node).get(part.replace("~1", "/").replace("~0", "~"))
    return node if isinstance(node, dict) else None


def _known_file(tree: register._Tree, path: object, prefixes: tuple[str, ...]) -> str | None:
    if not isinstance(path, str) or not path or len(path) > 400:
        return None
    try:
        normalized = normalize_path(path)
    except GefiModelError:
        return None
    place = tree.place(normalized)
    return place if place and place.startswith(prefixes) else None


def _replay(tree: register._Tree, item: dict[str, Any]) -> list[str]:
    """A record of a named successful replay, never a new run or a verification of its outcome."""
    found = set()
    for trial in _records(item.get("replayedBy")):
        path = _known_file(
            tree, trial.get("test"), ("platform/evaluation/tests/", register.ENGINE, "platform/ci/tests/")
        )
        observed = _mapping(trial.get("observed"))
        if (
            path
            and type(observed.get("tests")) is int
            and observed["tests"] > 0
            and type(observed.get("failed")) is int
            and observed["failed"] == 0
            and isinstance(trial.get("group"), str)
            and trial["group"]
        ):
            found.add(path)
    return sorted(found)


def _examples(
    tree: register._Tree, version: dict[str, Any], rows: list[tuple[int, dict[str, Any]]]
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    declaration = version["declaration"]
    if not rows:
        return "unlisted", [], []
    if len(rows) != 1:
        return "ambiguous_inventory_binding", [], []
    position, row = rows[0]
    if (
        declaration["state"] != "verified"
        or row.get("sha256") != declaration["sha256"]
        or row.get("version") != version["version"]
    ):
        return "stale_inventory_binding", [], []
    examples = []
    for index, value in enumerate(_records(row.get("examples"))):
        path = _known_file(tree, value.get("path"), (register.DECLARATIONS, DOCS + "examples/"))
        check = tree.check(path, value.get("sha256"))
        kind = value.get("kind")
        sibling = declaration["path"].removesuffix(".json") + "-example.json"
        if path is not None and not (
            (kind == "declaration-example" and path == sibling)
            or (kind == "published-example" and path.startswith(DOCS + "examples/"))
        ):
            check["state"] = "invalid_example_binding"
        examples.append(
            {
                **check,
                "kind": _text(value.get("kind"), 60),
                "inventory": _cite(tree, EXAMPLES, pointer=f"/rows/{position}/examples/{index}"),
                "recorded_replay_tests": _replay(tree, value) if check["state"] == "verified" else [],
            }
        )
    verified = [example for example in examples if example["state"] == "verified"]
    state = (
        "recorded_replay" if any(example["recorded_replay_tests"] for example in verified) else
        "verified_bytes" if verified else "unverified_examples" if examples else "no_example"
    )  # fmt: skip
    guides = []
    targets = {declaration["path"], *(checked["path"] for checked in verified)}
    for tag in _texts(_mapping(row.get("published")).get("guides")):
        name, _, line = tag.rpartition(":")
        if not line.isascii() or not line.isdigit() or len(line) > 8:
            continue
        path = _known_file(tree, name, (DOCS,))
        if path and _points_to(tree, path, int(line), targets):
            guides.append({"association": "verified_guide_link", **_cite(tree, path, line=int(line))})
    return state, examples, guides


def _points_to(tree: register._Tree, path: str, line: int, targets: set[str]) -> bool:
    lines = tree.data(path).decode("utf-8", "replace").splitlines()
    if not 1 <= line <= len(lines) or suspicion(lines[line - 1]):
        return False
    for target in re.findall(r"\]\(([^)\s]+)\)", lines[line - 1]):
        relative = target.split("#", 1)[0]
        if (
            relative
            and ":" not in relative
            and not relative.startswith("/")
            and posixpath.normpath(posixpath.join(posixpath.dirname(path), relative)) in targets
        ):
            return True
    return False


def _version(tree: register._Tree, version: dict[str, Any], rows: list[tuple[int, dict[str, Any]]]) -> dict[str, Any]:
    declaration = version["declaration"]
    if declaration["state"] == "verified" and not any(
        p in version["problems"] for p in ("declares_another_model", "declares_another_version")
    ):
        # The register checked duplicate keys. Preserve schema numbers exactly for comparison.
        value = _mapping(json.loads(tree.data(declaration["path"]), parse_float=Decimal, parse_constant=Decimal))
    else:
        value = {}
        # A digest match to another model is not a valid association.
        rows = []
    state, examples, guides = _examples(tree, version, rows)
    sides = {
        side: _schema(
            value.get(f"{side}Schema"),
            _cite(tree, declaration["path"], pointer=f"/{side}Schema") if value else {},
        )
        for side in ("input", "output")
    }
    return {
        "key": version["key"],
        "tag": version["version"],
        "relation": version["relation"],
        "declaration": declaration,
        "capability": _text(value.get("capability"), 100),
        "permitted_use_record": _texts(value.get("permittedUse")),
        "limitations_record": _texts(value.get("limitations")),
        "semantics": {
            field: text
            for field in ("horizon", "rounding", "missingValues", "dataRequirement")
            if (text := _text(value.get(field), 240))
        },
        "units_record": {key: held for key, v in _mapping(value.get("units")).items() if (held := _text(v, 120))},
        **sides,
        "entry": version["entry"],
        "engine_blob": version["module"],
        "dependencies": version["dependencies"],
        "missing_from_declaration": (version["imports"] or {}).get("not_declared", []),
        "import_closure": version["import_closure"],
        "ownership": version["ownership"]["state"],
        "route": version["states"]["routed"],
        "register_outcome": version["states"]["experiment"],
        "experiment_evidence": version["experiment_evidence"],
        "blockers": sorted(set(version["problems"])),
        "example_status": state,
        "examples": examples,
        "guides": guides,
    }


def _method(
    tree: register._Tree, model: str, checked: dict[str, Any], *, experiment: str | None = None
) -> dict[str, Any]:
    row = _mapping(_document(tree, checked["path"])) if checked["state"] == "verified" else {}
    if row and (row.get("modelDefinitionId") != model or (experiment and row.get("experimentId") != experiment)):
        row = {}
        checked = {**checked, "state": "identity_mismatch"}
    baseline = _mapping(row.get("baseline"))
    metrics = [
        {"id": text, "unit": _text(item.get("unit"), 120), "operator": _text(item.get("operator"), 16)}
        for item in _records(row.get("criteria"))[:64]
        if (text := _text(item.get("metricId") or item.get("id"), 160))
    ]
    return {
        **checked, "described": bool(row), "experiment_id": _text(row.get("experimentId")),
        "engine_record": _text(row.get("engine") or row.get("producer"), 160),
        "baseline_kind": _text(baseline.get("kind"), 160), "comparators": _texts(row.get("comparators")),
        "metrics": metrics, "proof_status_record": _text(row.get("proofStatus"), 100),
        "limitations_record": _texts(row.get("limitations")),
    }  # fmt: skip


def _study_outcome(study: Mapping[str, Any], model_record: Mapping[str, Any]) -> str | None:
    records = model_record.get("registered_studies", {}).get(study["study"])
    options = records if isinstance(records, list) else [records]
    matches = [row for row in options if isinstance(row, dict) and row.get("protocolSha256") == study["stated"]]
    return _text(_mapping(matches[0].get("outcome")).get("recordedStatus"), 100) if len(matches) == 1 else None


def _group(tree: register._Tree, contents: Mapping[str, Any]) -> dict[str, list[tuple[int, dict[str, Any]]]]:
    if contents and contents.get("schema") != EXAMPLE_SCHEMA:
        raise GefiModelError("example_inventory_schema_unsupported", EXAMPLES)
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    paths: list[str] = []
    for n, row in enumerate(_records(contents.get("rows"))):
        place = _known_file(tree, row.get("declaration"), (register.DECLARATIONS,))
        if place is None:
            continue
        groups[place].append((n, row))
        paths.extend(
            p
            for example in _records(row.get("examples"))
            if (p := _known_file(tree, example.get("path"), (register.DECLARATIONS, DOCS + "examples/")))
        )
    tree.hash_evidence(paths)
    return groups


def _documentation(tree: register._Tree, slug: str, links: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    if not _SLUG.fullmatch(slug):
        return
    named = links.get(slug)
    if isinstance(named, str) and named.startswith(_RESEARCH_ROOT):
        path = _known_file(tree, named.removeprefix(_RESEARCH_ROOT), (DOCS,))
        if path:
            yield {"association": "public_research_link", **_cite(tree, path)}
    inferred = DOCS + slug + "-research.md"
    if inferred in tree.entries and named != _RESEARCH_ROOT + inferred:
        yield {"association": "exact_slug_filename", **_cite(tree, inferred)}


def _question(tree: register._Tree, rows: Mapping[str, Any], experiment: str) -> dict[str, Any] | None:
    row = _mapping(rows.get(experiment))
    if question := _text(row.get("question")):
        return {
            "question": question,
            "state_record": _text(row.get("state"), 60),
            "explanation_record": _text(row.get("says"), 1000),
            "parts": _texts(row.get("parts")),
            "views": _texts(row.get("views")),
            "reference": _cite(tree, QUESTIONS, pointer=f"/{_pointer(experiment)}"),
        }
    return None


def _model(
    tree: register._Tree,
    definition: dict[str, Any],
    public: dict[str, Any],
    question: dict[str, Any] | None,
    found: dict[str, Any],
    groups: dict[str, list[tuple[int, dict[str, Any]]]],
    research: Mapping[str, Any],
) -> dict[str, Any]:
    identity = str(definition["id"])
    experiment = str(definition.get("experimentId") or "")
    slug = str(definition.get("slug") or "")
    record = found["record"]
    by_version = found["versions"]
    versions = {key: _version(tree, v, groups.get(v["declaration"]["path"], [])) for key, v in by_version.items()}
    trial = _mapping(record.get("experiment"))
    checked = tree.check(
        register.EXPERIMENT_PROTOCOLS + f"{experiment}.json" if re.fullmatch(r"GF-M[0-9]+", experiment) else None,
        trial.get("protocolSha256"),
    )
    methods = [
        {"kind": "registered_study", **_method(tree, identity, study), "outcome_record": _study_outcome(study, record)}
        for study in found["study_sources"]
    ]
    if trial:
        methods.insert(
            0,
            {
                "kind": "registered_experiment",
                "outcome_record": _text(trial.get("status"), 80),
                **_method(tree, identity, checked, experiment=experiment),
            },
        )
    documents = list(_documentation(tree, slug, research))
    shared_conflict = bool(public) and any(
        field in public and public[field] != definition.get(field) for field in ("experimentId", "slug")
    )
    description = None if shared_conflict else _text(public.get("purpose"))
    placeholder = description is not None and description.startswith("Planned catalogue definition:")
    tasks = set()
    if question and question["state_record"] in ("answered", "partly") and question["explanation_record"]:
        tasks.add("recorded_explanation")
    if any(v["input"] and v["input"]["fields"] and v["output"] and v["output"]["fields"] for v in versions.values()):
        tasks.add("contract_comparison")
    if any(
        method["described"] and (method["metrics"] or method["comparators"] or method["baseline_kind"])
        for method in methods
    ):
        tasks.add("method_comparison")
    if any(v["example_status"] in ("recorded_replay", "verified_bytes") for v in versions.values()):
        tasks.add("example_review")
    blockers = [f"{task}_unavailable" for task in TASKS if task not in tasks]
    if description is None or placeholder:
        blockers.append("definition_purpose_missing_or_generic")
    if shared_conflict:
        blockers.append("shared_definition_identity_conflict")
    if not documents and not any(v["guides"] for v in versions.values()):
        blockers.append("no_bound_documentation")
    if not versions:
        blockers.append("no_declared_version")
    if not found["registered_in"]:
        blockers.append("not_in_evidence_register")
    if not any(v["example_status"] == "recorded_replay" for v in versions.values()):
        blockers.append("no_verified_bytes_with_recorded_replay")
    if not any(
        v["experiment_evidence"] and v["experiment_evidence"]["bound_to_declaration"] for v in versions.values()
    ):
        blockers.append("no_version_bound_experiment_protocol")
    if not any(v["import_closure"] == "complete" and not v["blockers"] for v in versions.values()):
        blockers.append("no_unblocked_complete_version")
    return {
        "id": identity, "experiment_id": experiment, "slug": slug, "name": _text(definition.get("name")) or identity,
        "family": _text(definition.get("category")), "wing": _text(definition.get("wing")),
        "defined_in": _cite(tree, **found["defined_in"]),
        "registered_in": _cite(tree, **found["registered_in"]) if found["registered_in"] else None,
        "shared_definition": _cite(tree, register.CATALOGUE, pointer=public["_pointer"]) if public else None,
        "catalogue_availability_record": None if shared_conflict else _text(public.get("availability")),
        "purpose_record": description, "purpose_generic": placeholder,
        "question_record": question, "documentation": documents, "versions": versions, "methods": methods,
        "evidence_state_record": record.get("evidence_state"),
        "disagreements_record": sorted(record.get("disagreements", {})),
        "routed_records": found["routed"],
        "tasks": sorted(tasks), "blockers": sorted(blockers),
        "qualification": "unverified",
    }  # fmt: skip


class Catalogue:
    """A read-only, commit-pinned projection and in-memory evidence index."""

    def __init__(self, git: Git, commit: str) -> None:
        tree = register._Tree(git, commit)
        checked = register._read(tree)
        tree.fetch([EXAMPLES, QUESTIONS, RESEARCH_LINKS])
        groups = _group(tree, _mapping(_document(tree, EXAMPLES)))
        questions = _mapping(_document(tree, QUESTIONS))
        research = _mapping(_document(tree, RESEARCH_LINKS))
        shared = {
            row["id"]: {**row, "_pointer": f"/{n}"}
            for n, row in enumerate(_records(_document(tree, register.CATALOGUE)))
            if isinstance(row.get("id"), str)
        }
        self.commit = tree.commit
        self.agreement = checked["agreement"]
        self.sources = [
            _cite(tree, path) if path in tree.entries else {"path": path, "sha256": None}
            for path in (
                register.DEFINITIONS,
                register.CATALOGUE,
                register.REGISTER,
                EXAMPLES,
                QUESTIONS,
                RESEARCH_LINKS,
            )
        ]
        self.models = {}
        self.aliases: dict[str, set[str]] = defaultdict(set)
        self.postings: dict[str, dict[str, list[tuple[int, str, dict[str, Any]]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for row in register._definitions(tree):
            model = row["id"]
            self.models[model] = evidence = _model(
                tree,
                row,
                shared.get(model, {}),
                _question(tree, questions, str(row.get("experimentId", ""))),
                checked["models"][model],
                groups,
                research,
            )
            for identifier in (model, evidence["slug"], evidence["experiment_id"], evidence["name"]):
                if identifier:
                    self.aliases[identifier.casefold()].add(model)
            for weight, kind, value, reference in _search_fields(evidence):
                for token in _tokens(value):
                    self.postings[token][model].append((weight, kind, reference))
        self.register_only = sorted(checked["models"].keys() - self.models.keys())
        declared_paths = {
            v["declaration"]["path"] for held in checked["models"].values() for v in held["versions"].values()
        }
        self.unbound_inventory = sorted(groups.keys() - declared_paths)

    def report(self) -> dict[str, Any]:
        models = tuple(self.models.values())
        versions = [v for model in models for v in model["versions"].values()]
        return {
            "contract": "gefi.model.catalogue-coverage.draft",
            "commit": self.commit,
            "sources": self.sources,
            "agreement": self.agreement,
            "definitions": len(models),
            "versions": len(versions),
            "register_only_excluded": self.register_only,
            "inventory_outside_register": self.unbound_inventory,
            "wings": dict(sorted(Counter(m["wing"] or "unstated" for m in models).items())),
            "families": dict(sorted(Counter(m["family"] or "unstated" for m in models).items())),
            "task_coverage": {task: sum(task in m["tasks"] for m in models) for task in TASKS},
            "definition_blockers": dict(sorted(Counter(k for model in models for k in model["blockers"]).items())),
            "version_blockers": dict(sorted(Counter(k for row in versions for k in row["blockers"]).items())),
            "registered_evidence": dict(
                sorted(Counter(m["evidence_state_record"] or "unstated" for m in models).items())
            ),
            "catalogue_availability": dict(
                sorted(Counter(m["catalogue_availability_record"] or "unstated" for m in models).items())
            ),
            "protocol_checks": dict(sorted(Counter(p["state"] for m in models for p in m["methods"]).items())),
            "route_checks": dict(sorted(Counter(r["state"] for m in models for r in m["routed_records"]).items())),
            "example_coverage": dict(sorted(Counter(v["example_status"] for v in versions).items())),
            "qualified": [],
            "model_coverage": [
                {
                    key: m[key]
                    for key in (
                        "id",
                        "experiment_id",
                        "name",
                        "family",
                        "tasks",
                        "blockers",
                        "evidence_state_record",
                        "qualification",
                    )
                }
                | {"versions": len(m["versions"])}
                for m in models
            ],
        }

    def model(self, selector: str) -> dict[str, Any]:
        matches = self.aliases.get(selector.casefold(), set())
        if len(matches) != 1:
            raise GefiModelError("catalogue_model_unknown" if not matches else "catalogue_model_ambiguous", selector)
        return self.models[next(iter(matches))]

    def search(
        self,
        query: str,
        *,
        domain: str | None = None,
        task: str | None = None,
        input_field: str | None = None,
        output_field: str | None = None,
        dependency: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        if limit not in range(1, 101) or len(query) > 1000:
            raise GefiModelError("catalogue_query_invalid", "limit must be 1 to 100 and query at most 1,000 characters")
        if task is not None and task not in TASKS:
            raise GefiModelError("catalogue_task_unknown", task)
        wanted = _tokens(query)
        domain_terms = _tokens(domain) if domain is not None else set()
        exact = self.aliases.get(query.strip().casefold())
        totals: dict[str, int] = defaultdict(int)
        hits_by_source: dict[str, dict[tuple[str, str, str | int], tuple[int, dict[str, Any]]]] = defaultdict(dict)
        for word in sorted(wanted):
            for model, posts in self.postings.get(word, {}).items():
                totals[model] += max(weight for weight, _, _ in posts) * max(
                    1, len(self.models) // len(self.postings[word])
                )
                per_word: dict[tuple[str, str, str | int], tuple[int, dict[str, Any]]] = {}
                for weight, kind, reference in posts:
                    key = (kind, reference["path"], reference.get("pointer") or reference.get("line", ""))
                    if key not in per_word or weight > per_word[key][0]:
                        per_word[key] = (weight, reference)
                for key, (weight, reference) in per_word.items():
                    count = hits_by_source[model].get(key, (0, reference))[0]
                    hits_by_source[model][key] = (count + weight, reference)
        names = (exact or self.models.keys()) if not wanted or exact else totals.keys()
        hits = []
        for model in names:
            m = self.models[model]
            if domain is not None and (
                not domain_terms or not domain_terms <= (_tokens(m["wing"] or "") | _tokens(m["family"] or ""))
            ):
                continue
            if task and task not in m["tasks"]:
                continue
            selected = (
                _field_matches(m, input_field, output_field, dependency)
                if any(value is not None for value in (input_field, output_field, dependency))
                else None
            )
            if selected == []:
                continue
            evidence = [
                {"facet": key[0], **reference}
                for key, (_, reference) in sorted(
                    hits_by_source[model].items(), key=lambda item: (-item[1][0], *map(str, item[0]))
                )[:8]
            ]
            hits.append(
                {
                    "id": model,
                    "experiment_id": m["experiment_id"],
                    "name": m["name"],
                    "family": m["family"],
                    "tasks": m["tasks"],
                    "qualification": m["qualification"],
                    "matched": sorted({r["facet"] for r in evidence}),
                    "matching_evidence": evidence,
                    "matching_versions": selected,
                    "score": totals[model],
                    "reference": m["defined_in"],
                }
            )
        return sorted(hits, key=lambda hit: (-hit["score"], hit["id"]))[:limit]  # fmt: skip

    def compare(
        self, left: str, right: str, *, left_version: str | None = None, right_version: str | None = None
    ) -> dict[str, Any]:
        a, b = self.model(left), self.model(right)
        x, y = _select(a, left_version), _select(b, right_version)
        sides = {side: _difference(x.get(side), y.get(side)) for side in ("input", "output")}
        for side in ("input", "output"):
            sides[side]["scope"] = "structural_fields_only"
        return {
            "contract": "gefi.model.catalogue-method-comparison.draft", "commit": self.commit,
            "left": _comparison_side(a, x), "right": _comparison_side(b, y), **sides,
            "dependencies": _dependency_difference(x, y),
            "method_metrics": _method_difference(a, b),
            "comparison_digest": digest([self.commit, a["id"], x.get("key"), b["id"], y.get("key")]),
            "comparable_performance": "unestablished", "authorizes": False,
        }  # fmt: skip


def _search_fields(model: Mapping[str, Any]) -> Iterator[tuple[int, str, str, dict[str, Any]]]:
    definition = model["defined_in"]
    for key in ("name", "slug", "experiment_id", "id"):
        yield 8, "identity", model[key], definition
    for key in ("family", "wing"):
        yield 3, "domain", model[key] or "", definition
    if not model["purpose_generic"] and model["shared_definition"]:
        yield 2, "purpose", model["purpose_record"] or "", model["shared_definition"]
    if question := model["question_record"]:
        yield 4, "recorded_question", question["question"], question["reference"]
        yield 1, "recorded_explanation", question["explanation_record"] or "", question["reference"]
    for document in model["documentation"]:
        yield 2, "documentation", document["path"].rsplit("/", 1)[-1], document
    for version in model["versions"].values():
        declaration = version["declaration"]
        yield 3, "version", version["tag"], model["registered_in"]
        if declaration["state"] != "verified" or any(
            flag in version["blockers"] for flag in ("declares_another_model", "declares_another_version")
        ):
            continue
        reference = {key: declaration[key] for key in ("path", "sha256")}
        for side in ("input", "output"):
            if shape := version[side]:
                yield 3, side, " ".join(shape["fields"]), shape["reference"]
        yield (
            2,
            "capability",
            " ".join(version["permitted_use_record"]) + " " + (version["capability"] or ""),
            reference,
        )
        yield 1, "dependency", " ".join(d["path"] for d in version["dependencies"] if d["path"]), reference
        for example in version["examples"]:
            if example["state"] == "verified":
                yield 1, "example", example["path"].rsplit("/", 1)[-1], {k: example[k] for k in ("path", "sha256")}
    for method in model["methods"]:
        if method["described"]:
            reference = {key: method[key] for key in ("path", "sha256")}
            yield (
                2,
                "method",
                " ".join(
                    [method["baseline_kind"] or "", *method["comparators"], *(item["id"] for item in method["metrics"])]
                ),
                reference,
            )


def _field_matches(
    model: Mapping[str, Any], input_field: str | None, output_field: str | None, dependency: str | None
) -> list[str]:
    """The conjunction must hold within a single version."""
    return [
        key
        for key, version in model["versions"].items()
        if version["declaration"]["state"] == "verified"
        and not {"declares_another_model", "declares_another_version"}.intersection(version["blockers"])
        and (input_field is None or input_field in (version["input"] or {}).get("fields", []))
        and (output_field is None or output_field in (version["output"] or {}).get("fields", []))
        and (
            dependency is None
            or any(item["path"] == dependency and item["state"] == "verified" for item in version["dependencies"])
        )
    ]


def _select(model: Mapping[str, Any], version: str | None) -> dict[str, Any]:
    versions: dict[str, dict[str, Any]] = model["versions"]
    if version is not None:
        if version not in versions:
            raise GefiModelError("catalogue_version_unknown", f"{model['id']} {version}")
        return versions[version]
    return next(iter(versions.values())) if len(versions) == 1 else {}


def _difference(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    if not left or not right:
        return {"same_schema_digest": None, "left_only": None, "right_only": None, "partial": None}
    a, b = set(left["fields"]), set(right["fields"])
    return {
        "same_schema_digest": left["schema_sha256"] == right["schema_sha256"],
        "left_only": sorted(a - b), "right_only": sorted(b - a), "partial": left["partial"] or right["partial"],
        "left_reference": left["reference"], "right_reference": right["reference"],
    }  # fmt: skip


def _dependency_difference(left: dict[str, Any], right: dict[str, Any]) -> dict[str, list[str]] | None:
    if not left.get("input") or not right.get("input"):
        return None
    a = {d["path"]: d["sha256"] for d in left["dependencies"] if d["path"]}
    b = {d["path"]: d["sha256"] for d in right["dependencies"] if d["path"]}
    return {
        "left_only": sorted(a.keys() - b.keys()),
        "right_only": sorted(b.keys() - a.keys()),
        "shared_changed": sorted(p for p in a.keys() & b.keys() if a[p] != b[p]),
    }


def _method_difference(left: dict[str, Any], right: dict[str, Any]) -> dict[str, list[tuple[str, str | None]]]:
    def metrics(held: dict[str, Any]) -> set[tuple[str, str | None]]:
        return {
            (metric["id"], metric["unit"])
            for method in held["methods"]
            if method["described"]
            for metric in method["metrics"]
        }

    a, b = metrics(left), metrics(right)

    def ordered(items: set[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
        return sorted(items, key=lambda pair: (pair[0], pair[1] or ""))

    return {"shared_names_and_units": ordered(a & b), "left_only": ordered(a - b), "right_only": ordered(b - a)}


def _comparison_side(model: Mapping[str, Any], version: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": model["id"], "name": model["name"], "definition": model["defined_in"],
        "register": model["registered_in"], "version": version or None,
        "selectable_versions": sorted(model["versions"]),
        "version_selection": "selected" if version else "explicit_required" if model["versions"] else "no_declaration",
        "model_level_methods": model["methods"], "disagreements_record": model["disagreements_record"],
        "blockers": model["blockers"],
    }  # fmt: skip
