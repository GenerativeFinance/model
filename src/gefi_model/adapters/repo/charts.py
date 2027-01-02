"""Public recorded-chart snapshots and indexed evidence lookup for one product commit (#261)."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass
from itertools import batched
from typing import Any

from pydantic import ValidationError

from gefi_model.adapters.repo.chart_contract import ChartDocument
from gefi_model.adapters.repo.chart_evidence import CheckedView, SourceBlob, check_view
from gefi_model.adapters.repo.chart_rows import CellTrace, ChartError, Record, load
from gefi_model.adapters.repo.git import Entry, Git, GitError
from gefi_model.adapters.repo.register import REGISTER
from gefi_model.canonical import digest

DIRECTORY = "platform/apps/web/src/lib/site/model-charts"
LOADER = f"{DIRECTORY}/index.ts"
DEFINITIONS = "platform/apps/web/scripts/model-chart-sources.json"
PRODUCT = "GenerativeFinance/gefi"
_MODEL = re.compile(r"GF-M[0-9]{2}")
_CHART_FILE = re.compile(r"gf-m[0-9]{2}\.json")
_SOURCE_PATH = re.compile(r"platform/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.json")
_MODES = {"100644", "100755"}
_MAX_BLOB = 32 * 1024 * 1024
_METADATA = frozenset({LOADER, DEFINITIONS, REGISTER})
MAX_BATCH_ROWS = 400
MAX_BATCH_FIELDS = 12


def _regular(entry: Entry | None) -> str | None:
    return entry[1] if entry is not None and entry[0] in _MODES else None


def _safe_source(path: str) -> bool:
    return bool(_SOURCE_PATH.fullmatch(path)) and ".." not in path and "_models" not in path


def _table(text: str, table: str, item: str) -> dict[str, str]:
    body = re.search(rf"^const {table}: [^\n]+? = Object\.freeze\(\{{\s*\n(.*?)^\}}\);", text, re.M | re.S)
    if body is None:
        raise ChartError("chart_loader_unrecognized", f"could not identify the static {table} table")
    rows = {}
    for line in body[1].splitlines():
        if not line.strip():
            continue
        found = re.fullmatch(item, line.strip(), re.ASCII)
        if found is None or found[1] in rows:
            raise ChartError("chart_loader_unrecognized", f"ambiguous or unsupported {table} entry")
        rows[found[1]] = found[2]
    return rows


@dataclass(frozen=True)
class ModelCharts:
    model: str
    slug: str | None
    family: str | None
    definition_id: str | None
    state: str
    chart_blob: str | None
    views: dict[str, CheckedView]
    reason: str | None = None

    def identity(self) -> Record:
        return {
            "model": self.model,
            "slug": self.slug,
            "family": self.family,
            "definition_id": self.definition_id,
            "version": None,
            "version_state": "unattested",
            "source_kind": "recorded_public_example",
            "status": self.state,
            "blob": self.chart_blob,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class BuildStats:
    rebuilt_models: int
    reused_models: int
    blobs_read: int
    bytes_read: int


def _blobs(git: Git, oids: set[str]) -> tuple[dict[str, bytes], dict[str, str]]:
    held: dict[str, bytes] = {}
    failures: dict[str, str] = {}
    if not oids:
        return held, failures
    try:
        sizes = git.sizes(oids)
    except GitError:
        sizes = {}
        for oid in oids:
            try:
                sizes.update(git.sizes([oid]))
            except GitError:
                failures[oid] = "source_blob_unavailable"
    limits = {oid for oid, size in sizes.items() if size > _MAX_BLOB}
    failures.update(dict.fromkeys(limits, "source_blob_too_large"))
    for batch in batched(sorted(oids - failures.keys()), 8):
        try:
            held.update(git.blobs(batch))
        except GitError:
            for oid in batch:
                try:
                    held.update(git.blobs([oid]))
                except GitError:
                    failures[oid] = "source_blob_unavailable"
    return held, failures


def _source_paths(spec: Record) -> set[str]:
    held = spec.get("files", {})
    if not isinstance(held, dict):
        return set()
    return {entry["path"] for entry in held.values() if isinstance(entry, dict) and isinstance(entry.get("path"), str)}


def _sources(
    paths: set[str],
    tree: dict[str, Entry],
    data: dict[str, bytes],
    failures: dict[str, str],
) -> dict[str, SourceBlob]:
    out = {}
    parsed: dict[str, SourceBlob] = {}
    for path in sorted(paths):
        oid = _regular(tree.get(path))
        if not _safe_source(path):
            out[path] = SourceBlob("", None, problem="source_path_refused")
        elif oid is None:
            out[path] = SourceBlob("", None, problem="source_missing" if path not in tree else "source_not_file")
        elif oid in failures:
            out[path] = SourceBlob(oid, None, problem=failures[oid])
        else:
            if oid not in parsed:
                raw = data[oid]
                sha = hashlib.sha256(raw).hexdigest()
                try:
                    parsed[oid] = SourceBlob(oid, sha, load(raw, exact=True))
                except ChartError as error:
                    parsed[oid] = SourceBlob(oid, sha, problem=error.code)
            out[path] = parsed[oid]
    return out


def _register(document: Any) -> dict[str, Record]:
    rows: dict[str, Record] = {}
    definitions: set[str] = set()
    slugs: set[str] = set()
    if not isinstance(document, dict) or not isinstance(document.get("models"), list):
        raise ChartError("chart_register_invalid", "expected the product evidence register")
    for row in document["models"]:
        if not isinstance(row, dict):
            raise ChartError("chart_register_invalid", "invalid model in the product evidence register")
        model = row.get("experimentId")
        if not isinstance(model, str) or not _MODEL.fullmatch(model):
            continue
        if model in rows or not all(
            isinstance(row.get(key), str) and row[key] for key in ("slug", "family", "definitionId")
        ):
            raise ChartError("chart_register_invalid", "ambiguous or incomplete chart model identity")
        definition, slug = row["definitionId"].casefold(), row["slug"].casefold()
        if definition in definitions or slug in slugs:
            raise ChartError("chart_register_invalid", "multiple chart models share a definition or slug")
        definitions.add(definition)
        slugs.add(slug)
        rows[model] = {key: row[key] for key in ("slug", "family", "definitionId")}
    return rows


def _index_model(
    model: str,
    identity: Record,
    oid: str | None,
    spec: Record,
    raw: bytes | None,
    blobs: dict[str, SourceBlob],
    reason: str | None,
    no_chart_note: str | None,
    require_presentation: bool,
) -> ModelCharts:
    keys: tuple[str | None, str | None, str | None] = (
        identity.get("slug"),
        identity.get("family"),
        identity.get("definitionId"),
    )
    if reason is not None:
        state = "no_chart" if reason == "chart_no_table" else "unavailable"
        return ModelCharts(model, *keys, state, oid, {}, no_chart_note if state == "no_chart" else reason)
    try:
        if raw is None:
            raise ChartError("chart_blob_unavailable", "chart bytes are unavailable")
        document = ChartDocument.model_validate(load(raw))
        if document.model != model or document.slug != keys[0]:
            raise ChartError("chart_model_mismatch", "file model or slug differs from the product register")
        view_specs = spec["views"]
        definitions = {v["id"]: v for v in view_specs}
        ids = [v.get("id") for v in document.views]
        if len(definitions) != len(view_specs) or ids != list(definitions):
            raise ChartError("chart_view_catalogue_mismatch", "chart views and public definitions differ")
        views = {
            name: check_view(model, raw_view, definitions[name], spec, blobs, strict=require_presentation)
            for name, raw_view in zip(definitions, document.views, strict=True)
        }
    except ChartError as error:
        return ModelCharts(model, *keys, "unavailable", oid, {}, error.code)
    except (ValidationError, TypeError, KeyError, ValueError):
        return ModelCharts(model, *keys, "unavailable", oid, {}, "chart_document_invalid")
    return ModelCharts(model, *keys, "recorded", oid, views)


def _problem(
    model: str,
    expected: str | None,
    found: Entry | None,
    known: bool,
    defined: bool,
    no_chart: dict[str, str],
) -> str | None:
    if not known:
        return "chart_model_unregistered"
    if model in no_chart:
        return "chart_no_table" if expected is None and found is None and not defined else "chart_no_table_conflict"
    if expected is None:
        return "chart_not_listed" if found is not None or defined else "chart_no_table_undocumented"
    if expected != f"{model.lower()}.json":
        return "chart_loader_path_mismatch"
    if found is None:
        return "chart_file_missing"
    if _regular(found) is None:
        return "chart_file_not_regular"
    return None if defined else "chart_definition_missing"


@dataclass(frozen=True)
class _Plan:
    identity: Record
    entry: Entry | None
    spec: Record
    paths: frozenset[str]
    reason: str | None
    no_chart_note: str | None
    require_presentation: bool

    def key(self, tree: dict[str, Entry]) -> tuple[Any, ...]:
        return (
            self.identity,
            self.entry,
            self.spec,
            tuple((path, tree.get(path)) for path in sorted(self.paths)),
            self.reason,
            self.no_chart_note,
            self.require_presentation,
        )


@dataclass(frozen=True)
class _Inputs:
    oids: tuple[str, ...]
    imports: dict[str, str]
    no_chart: dict[str, str]
    identities: dict[str, Record]
    specs: Record
    require_presentation: bool


@dataclass(frozen=True)
class ChartDependency:
    path: str
    experiment: str
    definition: str | None
    view: str | None
    kind: str
    slice_digest: str | None = None


class ChartRepository:
    """Rebuild only models whose immutable chart, source, identity or selection inputs changed."""

    def __init__(self, git: Git) -> None:
        self.git = git
        self._previous: dict[str, tuple[tuple[Any, ...], ModelCharts]] = {}
        self._catalogue: _Inputs | None = None
        self.stats = BuildStats(0, 0, 0, 0)

    def build(self, revision: str) -> ChartIndex:
        git = self.git
        commit = git.commit(revision)
        before = git.read_blobs, git.read_bytes
        initial = git.ls_tree(commit, DIRECTORY, *_METADATA)
        if any(_regular(initial.get(path)) is None for path in _METADATA):
            raise ChartError("chart_catalogue_unavailable", "pinned product revision lacks the public chart inputs")
        inputs = self._inputs(initial)
        plans = self._plan(initial, inputs.imports, inputs.no_chart, inputs.identities,
                           inputs.specs, inputs.require_presentation)  # fmt: skip
        all_paths = {path for plan in plans.values() for path in plan.paths if _safe_source(path)}
        tree = git.ls_tree(commit, *sorted(all_paths)) if all_paths else {}
        built, reused = self._apply(plans, tree)
        self.stats = BuildStats(len(plans) - reused, reused, git.read_blobs - before[0], git.read_bytes - before[1])
        files = sum(_CHART_FILE.fullmatch(path.removeprefix(DIRECTORY + "/")) is not None for path in initial)
        return ChartIndex(commit, files, len(inputs.imports), built, plans, inputs.imports)

    def _inputs(self, initial: dict[str, Entry]) -> _Inputs:
        oids = tuple(initial[path][1] for path in sorted(_METADATA))
        if self._catalogue is not None and self._catalogue.oids == oids:
            return self._catalogue
        metadata = self.git.blobs(oids)
        loader = metadata[initial[LOADER][1]].decode("utf-8")
        imports = _table(loader, "FILES", r'"(GF-M[0-9]{2})":\s*\(\)\s*=>\s*import\("\./([a-z0-9.-]+\.json)"\),')
        reasons = _table(loader, "REASONS", r'"(GF-M[0-9]{2})":\s*("(?:[^"\\]|\\.)*"),')
        no_chart = {model: json.loads(text) for model, text in reasons.items()}
        identities = _register(load(metadata[initial[REGISTER][1]], exact=True))
        manifest = load(metadata[initial[DEFINITIONS][1]])
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema") != "gefi.web.model-chart-sources.v1"
            or not isinstance(manifest.get("models"), dict)
        ):
            raise ChartError("chart_definition_schema_unsupported", "expected the public chart source definitions")
        self._catalogue = _Inputs(oids, imports, no_chart, identities, manifest["models"], "$comment" in manifest)
        return self._catalogue

    @staticmethod
    def _plan(
        entries: dict[str, Entry],
        imports: dict[str, str],
        no_chart: dict[str, str],
        register: dict[str, Record],
        specs: dict[str, Any],
        require_presentation: bool,
    ) -> dict[str, _Plan]:
        files = {
            name.removesuffix(".json").upper(): entry
            for path, entry in entries.items()
            if _CHART_FILE.fullmatch(name := path.removeprefix(DIRECTORY + "/"))
        }
        models = files.keys() | imports.keys() | no_chart.keys() | register.keys() | specs.keys()
        plans = {}
        for model in sorted(models):
            spec = specs.get(model)
            reason = _problem(
                model, imports.get(model), files.get(model), model in register, isinstance(spec, dict), no_chart
            )
            spec = spec if isinstance(spec, dict) else {}
            paths = frozenset(_source_paths(spec))
            plans[model] = _Plan(register.get(model, {}), files.get(model), spec, paths,
                                 reason, no_chart.get(model), require_presentation)  # fmt: skip
        return plans

    def _apply(self, plans: dict[str, _Plan], tree: dict[str, Entry]) -> tuple[dict[str, ModelCharts], int]:
        keys = {model: plan.key(tree) for model, plan in plans.items()}
        reused = {model: saved for model, saved in self._previous.items() if model in keys and saved[0] == keys[model]}
        pending = {model: plan for model, plan in plans.items() if model not in reused}
        paths = {path for plan in pending.values() if plan.reason is None for path in plan.paths}
        objects = {
            oid for plan in pending.values() if plan.reason is None and (oid := _regular(plan.entry)) is not None
        }
        objects.update(oid for path in paths if _safe_source(path) and (oid := _regular(tree.get(path))) is not None)
        raw, failures = _blobs(self.git, objects)
        sources = _sources(paths, tree, raw, failures)
        built = {}
        for model, plan in plans.items():
            oid = _regular(plan.entry)
            built[model] = (
                reused[model][1]
                if model in reused
                else _index_model(
                    model,
                    plan.identity,
                    oid,
                    plan.spec,
                    raw.get(oid or ""),
                    sources,
                    plan.reason,
                    plan.no_chart_note,
                    plan.require_presentation,
                )
            )
        # A partial clone may gain the missing object at the very same commit later.
        self._previous = {
            model: (keys[model], found)
            for model, found in built.items()
            if found.reason != "chart_blob_unavailable"
            and not any("source_blob_unavailable" in view.reasons for view in found.views.values())
        }
        return built, len(reused)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).casefold()))


def _trace_data(trace: CellTrace, view: CheckedView) -> Record:
    sources = view.raw["sources"]
    found = next((item for item in sources if item["id"] == trace.source), None)
    return {
        "status": trace.state,
        "reason": trace.reason,
        "pointer": trace.pointer,
        "source": deepcopy(found),
    }


class ChartIndex:
    """An immutable public-catalogue snapshot. Search includes only the pinned product revision."""

    def __init__(
        self, commit: str, files: int, listed: int, models: dict[str, ModelCharts],
        plans: dict[str, _Plan], imports: dict[str, str],
    ) -> None:  # fmt: skip
        self.commit = commit
        self._models = models
        self._plans = plans
        self._imports = imports
        self._files, self._listed = files, listed
        self._postings: dict[tuple[str, str], set[int]] = defaultdict(set)
        self._fields: list[tuple[str, str, Record]] = []
        self._index_fields()

    def dependencies(self) -> Iterator[ChartDependency]:
        """Manifest-declared inputs, including sources a damaged chart cannot currently attest."""
        for experiment, chart in self._models.items():
            plan = self._plans[experiment]
            prefix = (experiment, chart.definition_id)
            yield ChartDependency(LOADER, *prefix, None, "chart_loader", digest([
                self._imports.get(experiment), plan.no_chart_note,
            ]))  # fmt: skip
            if plan.spec:
                # The verified tree already rejects duplicate keys in the manifest.
                yield ChartDependency(DEFINITIONS, *prefix, None, "chart_manifest", digest([
                    plan.spec, plan.require_presentation,
                ]))  # fmt: skip
            if plan.entry or experiment in self._imports:
                yield ChartDependency(f"{DIRECTORY}/{experiment.lower()}.json", *prefix, None, "recorded_chart")
            declared = {path for path in plan.paths if _safe_source(path)}
            observed = set()
            for name, view in chart.views.items():
                sources = view.raw.get("sources")
                for source in sources if isinstance(sources, list) else ():
                    path = source.get("path") if isinstance(source, dict) else None
                    if isinstance(path, str) and path in declared:
                        yield ChartDependency(path, *prefix, name, "chart_source")
                        observed.add(path)
            for path in sorted(declared - observed):
                yield ChartDependency(path, *prefix, None, "chart_source")

    def _index_fields(self) -> None:
        for model, info in self._models.items():
            for view_id, view in info.views.items():
                for kind in ("series", "columns", "levels"):
                    fields = view.raw.get(kind, [])
                    for item in fields if isinstance(fields, list) else ():
                        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                            continue
                        label = item.get("label")
                        if not isinstance(label, str):
                            continue
                        field = item.get("field") if kind != "levels" else item.get("place")
                        record = {"kind": kind, "id": item["id"], "label": label, "field": field}
                        n = len(self._fields)
                        self._fields.append((model, view_id, record))
                        for key, value in (
                            ("model", model),
                            ("chart", view_id),
                            ("series", item["id"]),
                            ("field", field),
                        ):
                            if isinstance(value, str):
                                self._postings[key, value].add(n)
                        axis = view.raw.get("order")
                        terms = [
                            info.slug,
                            info.family,
                            view_id,
                            view.raw.get("title"),
                            label,
                            field,
                            item.get("unit"),
                            axis.get("label") if isinstance(axis, dict) else None,
                            axis.get("kind") if isinstance(axis, dict) else None,
                        ]
                        for term in _words(" ".join(t for t in terms if isinstance(t, str))):
                            self._postings["concept", term].add(n)

    def search(
        self,
        *,
        model: str | None = None,
        chart: str | None = None,
        series: str | None = None,
        field: str | None = None,
        concept: str | None = None,
        limit: int = 20,
    ) -> list[Record]:
        if not 1 <= limit <= 100:
            raise ChartError("chart_limit_invalid", "chart search limit must be between 1 and 100")
        keys = [
            (key, value)
            for key, value in (("model", model), ("chart", chart), ("series", series), ("field", field))
            if value is not None
        ]
        if concept is not None:
            terms = _words(concept)
            if not terms:
                raise ChartError("chart_query_invalid", "concept must contain search terms")
            keys.extend(("concept", term) for term in terms)
        if keys:
            sets = sorted((self._postings.get(key, set()) for key in keys), key=len)
            chosen = sorted(sets[0].intersection(*sets[1:]))[:limit]
        else:
            chosen = list(range(min(limit, len(self._fields))))
        return [self._search_row(*self._fields[n]) for n in chosen]

    def _search_row(self, model: str, view_id: str, record: Record) -> Record:
        remembered = self._models[model]
        view = remembered.views[view_id]
        return {
            "commit": self.commit,
            "model": model,
            "version": None,
            "chart": view_id,
            **record,
            "view_reasons": list(view.reasons),
        }

    def model(self, model: str) -> Record:
        if model not in self._models:
            raise ChartError("chart_model_unknown", "model not in the chart catalogue")
        return {"commit": self.commit, **self._models[model].identity(), "views": sorted(self._models[model].views)}

    def _view(self, model: str, view_id: str) -> CheckedView:
        identity = self.model(model)
        if identity["status"] == "no_chart":
            raise ChartError("chart_no_table", identity["reason"])
        if identity["status"] != "recorded":
            raise ChartError("chart_model_unavailable", identity["reason"])
        if view_id not in self._models[model].views:
            raise ChartError("chart_view_unknown", "view not in the selected model")
        return self._models[model].views[view_id]

    def view(self, model: str, view_id: str) -> Record:
        view = self._view(model, view_id)
        return {
            "commit": self.commit,
            "identity": self._models[model].identity(),
            "recorded": deepcopy(view.raw),
            "presentation_state": view.presentation,
            "reasons": list(view.reasons),
            "sources_unresolved": dict(view.sources_unresolved or {}),
            "references": {
                key: [_trace_data(item, view) for item in values] for key, values in view.references.items()
            },
        }

    def cell(self, model: str, view_id: str, series: str, row: int) -> Record:
        return self._cell(self._view(model, view_id), model, view_id, series, row)

    def cells(self, model: str, view_id: str, fields: tuple[str, ...], start: int, stop: int) -> Record:
        """Return a bounded row-major selection from one immutable snapshot."""
        if type(start) is not int or type(stop) is not int or not 1 <= stop - start <= MAX_BATCH_ROWS or start < 0:
            raise ChartError("chart_range_invalid", f"select between 1 and {MAX_BATCH_ROWS} consecutive rows")
        if not 1 <= len(fields) <= MAX_BATCH_FIELDS or len(set(fields)) != len(fields):
            raise ChartError("chart_fields_invalid", f"select between 1 and {MAX_BATCH_FIELDS} distinct fields")
        view = self._view(model, view_id)
        rows = view.raw.get("rows")
        if not isinstance(rows, list) or stop > len(rows):
            raise ChartError("chart_row_unknown", "batch rows are not in the selected view")
        known = {
            entry["id"]
            for kind in ("series", "columns")
            if isinstance(items := view.raw.get(kind), list)
            for entry in items
            if isinstance(entry, dict) and isinstance(entry.get("id"), str)
        }
        if any(field not in known for field in fields):
            raise ChartError("chart_series_unknown", "series or column not in the selected view")
        cells = [self._cell(view, model, view_id, field, row) for row in range(start, stop) for field in fields]
        return {
            "commit": self.commit,
            "identity": self._models[model].identity(),
            "chart": view_id,
            "axis": deepcopy(view.raw.get("order")) if view.points else None,
            "presentation_state": view.presentation,
            "fields": list(fields),
            "start": start,
            "stop": stop,
            "status": "unresolved" if any(cell["status"] == "unresolved" for cell in cells) else "complete",
            "view_reasons": list(view.reasons),
            "row_labels": [
                {"row": row, "order": rows[row]["order"], "name": rows[row].get("name")}
                for row in range(start, stop)
                if view.points
            ],
            "cells": cells,
        }

    def _cell(self, view: CheckedView, model: str, view_id: str, series: str, row: int) -> Record:
        rows = view.raw.get("rows")
        if not isinstance(rows, list) or type(row) is not int or not 0 <= row < len(rows):
            raise ChartError("chart_row_unknown", "row not in the selected view")
        found = view.points.get(series)
        if found is None:
            if view.reasons:
                return {
                    "commit": self.commit,
                    "model": model,
                    "chart": view_id,
                    "source_kind": "recorded_public_example",
                    "presentation_state": view.presentation,
                    "series": series,
                    "row": row,
                    "status": "unresolved",
                    "reasons": list(view.reasons),
                    "source": None,
                    "pointer": None,
                }
            raise ChartError("chart_series_unknown", "series or column not in the selected view")
        for group, values in (("series", "values"), ("columns", "cells")):
            for i, item in enumerate(view.raw[group]):
                if item["id"] == series:
                    return {
                        "commit": self.commit,
                        "model": model,
                        "chart": view_id,
                        "version": None,
                        "source_kind": "recorded_public_example",
                        "presentation_state": view.presentation,
                        "series": series,
                        "row": row,
                        "order": rows[row]["order"],
                        "order_evidence": _trace_data(view.references["order"][row], view),
                        "field": item["field"],
                        "role": item["role"],
                        "unit": item["unit"],
                        "value": rows[row][values][i],
                        **_trace_data(found[row], view),
                    }
        raise ChartError("chart_series_unknown", "series or column not in the selected view")

    def matrix(self, register: Record) -> Record:
        """Join chart lineage to same-commit declaration evidence without assigning a chart version."""
        if register.get("repository") != PRODUCT or register.get("commit") != self.commit:
            raise ChartError("chart_register_pin_mismatch", "coverage needs the product register at the chart commit")
        models = {}
        for key, chart in self._models.items():
            candidate = register["models"].get(chart.definition_id)
            matched = candidate is not None and candidate["experiment_id"] == key
            versions = (
                {name: _version_evidence(entry) for name, entry in candidate["versions"].items()} if matched else {}
            )
            models[key] = {
                **chart.identity(),
                "register_join": "matched" if matched else "unresolved",
                "version_evidence": versions,
                "views": {name: _view_matrix(view) for name, view in chart.views.items()},
            }
        return {
            **self.coverage(),
            "register": {
                "counts": register["counts"],
                "agreement": register["agreement"],
                "stated_totals": register["stated_totals"],
                "problems": dict(Counter(item["code"] for item in register["problems"])),
            },
            "models": models,
            "scope": {
                "recorded_cells": "exact_observations_and_compatible_recorded_comparisons",
                "chart_version": "unattested",
                "calculation_replay": "not_attested_by_chart",
                "surface_coordinates": "not_in_chart_contract",
                "scenario_or_forecast_claims": "require_independent_semantics_and_authority",
            },
        }

    def coverage(self) -> Record:
        families: dict[str, Counter[str]] = defaultdict(Counter)
        forms: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        unresolved: list[Record] = []
        counts: Counter[str] = Counter()
        for model, item in self._models.items():
            family = families[item.family or "unregistered"]
            family[item.state] += 1
            counts[item.state] += 1
            if item.state == "unavailable":
                unresolved.append({"model": model, "reason": item.reason})
            for view_id, view in item.views.items():
                metrics = _coverage(view)
                form = str(view.raw.get("form", "unknown"))
                axis_shape = view.raw.get("order")
                axis = str(axis_shape.get("kind", "unknown")) if isinstance(axis_shape, dict) else "unknown"
                forms[form, axis].update(metrics)
                family.update(metrics)
                counts.update(metrics)
                if view.reasons:
                    unresolved.append(
                        {
                            "model": model,
                            "view": view_id,
                            "reasons": list(view.reasons),
                            "sources_unresolved": [
                                {"path": src["path"], "reason": (view.sources_unresolved or {})[src["id"]]}
                                for src in view.raw.get("sources", [])
                                if isinstance(src, dict)
                                and isinstance(src.get("path"), str)
                                and isinstance(src.get("id"), str)
                                and src["id"] in (view.sources_unresolved or {})
                            ],
                        }
                    )
        return {
            "repository": PRODUCT,
            "commit": self.commit,
            "source_kind": "recorded_public_example",
            "files": self._files,
            "listed": self._listed,
            "totals": dict(counts),
            "families": {family: dict(metrics) for family, metrics in sorted(families.items())},
            "forms": [{"form": form, "axis": axis, **metrics} for (form, axis), metrics in sorted(forms.items())],
            "no_chart": [item.identity() for item in self._models.values() if item.state == "no_chart"],
            "unresolved": unresolved,
            "qualifies": "nothing",
        }


def _coverage(view: CheckedView) -> Counter[str]:
    counts: Counter[str] = Counter({"views": 1})
    n = 0
    rows = view.raw.get("rows", ())
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict):
            n += sum(len(items) for key in ("values", "cells") if isinstance(items := row.get(key), list))
    counts.update(f"cells_{trace.state}" for group in view.points.values() for trace in group)
    counts["cells_unresolved"] += max(0, n - sum(len(group) for group in view.points.values()))
    counts["views_unresolved" if view.reasons else "views_verified"] += 1
    counts.update(f"references_{trace.state}" for group in view.references.values() for trace in group)
    return counts


def _version_evidence(entry: Record) -> Record:
    experiment = entry.get("experiment_evidence")
    return {
        "version": entry["version"],
        "relation": entry["relation"],
        "declaration_sha256": entry["declaration"]["sha256"],
        "declared": entry["states"]["declared"],
        "routed": entry["states"]["routed"],
        "available": entry["states"]["available"],
        "experiment": entry["states"]["experiment"],
        "import_closure": entry["import_closure"],
        "protocol": experiment["protocol"]["state"] if experiment else "no_record",
        "protocol_bound_to_declaration": bool(experiment and experiment["bound_to_declaration"]),
        "problems": list(entry["problems"]),
    }


def _view_matrix(view: CheckedView) -> Record:
    rows = view.raw.get("rows")
    row_count = len(rows) if isinstance(rows, list) else 0
    fields = {}
    for kind in ("series", "columns"):
        if not isinstance(items := view.raw.get(kind), list):
            continue
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            traces = view.points.get(item["id"], ())
            counts = Counter(trace.state for trace in traces)
            counts["unresolved"] += max(0, row_count - len(traces))
            form = item.get("number") if kind == "series" else item.get("value")
            fields[item["id"]] = {
                "role": item.get("role"),
                "unit": item.get("unit"),
                "form": form,
                "counts": dict(counts),
                "gaps": dict(Counter(trace.reason for trace in traces if trace.state == "gap")),
                "recorded_numeric_observations": counts["verified"] if form in ("decimal", "fraction") else 0,
            }
    labels = Counter(
        label
        for row in (rows if isinstance(rows, list) else ())
        if isinstance(row, dict) and isinstance(label := row.get("name", row.get("order")), str)
    )
    trial = view.references.get("test_outcome", ())
    evidence_state = trial[0].state if trial else "no_record"
    return {
        "form": view.raw.get("form"),
        "axis": view.raw.get("order"),
        "presentation_state": view.presentation,
        "counts": dict(_coverage(view)),
        "reasons": list(view.reasons),
        "repeated_display_labels": sum(count > 1 for count in labels.values()),
        "test_evidence": {
            "state": evidence_state,
            "outcome": view.raw["test"]["outcome"] if evidence_state == "verified" else None,
        },
        "fields": fields,
    }
