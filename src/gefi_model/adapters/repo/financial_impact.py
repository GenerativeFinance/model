"""Reverse lookup over chart and model evidence pinned to the same product tree."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from gefi_model.adapters.repo import register
from gefi_model.adapters.repo.chart_rows import ChartError
from gefi_model.adapters.repo.charts import PRODUCT, ChartIndex, ChartRepository
from gefi_model.adapters.repo.git import Change, Entry, Git
from gefi_model.errors import GefiModelError
from gefi_model.paths import normalize_path

Record = dict[str, Any]
MAX_PATHS = 64


@dataclass(frozen=True)
class _Link:
    kind: str
    model: str | None
    research_id: str | None
    version: str | None = None
    view: str | None = None
    route: str | None = None
    slice_digest: str | None = None

    def describe(self) -> Record:
        return {
            "kind": self.kind,
            "model": self.model,
            "research_id": self.research_id,
            "version_key": self.version,
            "view": self.view,
            "route_key": self.route,
        }


def _version_files(version: Record) -> Iterator[tuple[str, Record]]:
    yield "declaration", version["declaration"]
    if version["module"] is not None:
        yield "calculation_engine", version["module"]
    yield from (("declared_dependency", row) for row in version["dependencies"])
    yield from (("declared_evidence", row) for row in version["evidence"])
    yield from (("version_accountability", {"path": row["repository_path"]}) for row in version["ownership"]["records"])
    yield from (("static_import", {"path": path}) for path in (version["imports"] or {}).get("files", {}))
    if trial := version["experiment_evidence"]:
        yield "experiment_protocol", trial["protocol"]


def _safe(path: object) -> str | None:
    if not isinstance(path, str) or not path.startswith("platform/"):
        return None
    try:
        return normalize_path(path)
    except GefiModelError:
        return None


def _route_files(route: Record, entries: dict[str, Entry]) -> Iterator[str]:
    modules = set(route.get("modules", []))
    if isinstance(module := route.get("module"), str):
        modules.add(module)
    base = register.ENGINE + register.PACKAGE + "/"
    for module in modules:
        stem = module.replace(".", "/")
        if stem == "__init__":
            yield base + "__init__.py"
        else:
            yield from (path for path in (base + stem + ".py", base + stem + "/__init__.py") if path in entries)


class EvidenceImpact:
    """An exact reverse map of recorded evidence. Absent edges leave impact unknown."""

    def __init__(self, git: Git, charts: ChartIndex | None, evidence: Record) -> None:
        commit = git.commit(evidence.get("commit"))
        if evidence.get("repository") != PRODUCT or (charts is not None and commit != charts.commit):
            raise GefiModelError("financial_evidence_pin_mismatch", "choose one product commit for charts and register")
        self.commit = commit
        self._git = git
        self._evidence = evidence
        self._charts = charts
        self._links: dict[str, set[_Link]] = defaultdict(set)
        self._entries = git.ls_tree(self.commit)
        for model, held in evidence["models"].items():
            research = held["experiment_id"]
            for field, stamp in (("defined_in", "definition_sha256"), ("registered_in", "record_sha256")):
                if row := held[field]:
                    self._add(row["path"], _Link(field, model, research, slice_digest=held[stamp]))
            for route in held["routed"]:
                self._add(route["path"], _Link("api_route", model, research, route=route["id"]))
                for path in _route_files(route, self._entries):
                    self._add(path, _Link("api_import", model, research, route=route["id"]))
            for study in held["study_sources"]:
                self._add(study["path"], _Link("study_protocol", model, research))
            for key, version in held["versions"].items():
                for kind, checked in _version_files(version):
                    self._add(checked["path"], _Link(kind, model, research, version=key))
        if charts is not None:
            for link in charts.dependencies():
                self._add(link.path, _Link(link.kind, link.definition, link.experiment,
                                           view=link.view, slice_digest=link.slice_digest))  # fmt: skip
        for problem in evidence["problems"]:
            if problem["code"] in ("declaration_not_registered", "declaration_orphaned", "module_of_no_version"):
                named = problem.get("model")
                model = evidence["models"].get(named) if isinstance(named, str) else None
                self._add(problem["at"], _Link(problem["code"], named if model else None,
                                               model["experiment_id"] if model else None))  # fmt: skip

    @classmethod
    def open(cls, charts: ChartRepository, commit: str) -> EvidenceImpact:
        try:
            snapshot = charts.build(commit)
        except ChartError as error:
            if error.code != "chart_catalogue_unavailable":
                raise
            snapshot = None  # The locked product commit predates these chart catalogue inputs.
        return cls(charts.git, snapshot, register.read(charts.git, commit))

    def _add(self, path: object, link: _Link) -> None:
        if name := _safe(path):
            self._links[name].add(link)

    def paths(self) -> tuple[str, ...]:
        return tuple(sorted(self._links))

    def lookup(self, paths: Iterable[str]) -> Record:
        names = _paths(paths)
        if not names:
            raise GefiModelError("financial_impact_paths_required", "select product paths or compare two commits")
        rows = [self._row(path, set(), self._links.get(path, set())) for path in names]
        return self._report(rows)

    def compare(self, previous: EvidenceImpact, paths: Iterable[str] = ()) -> Record:
        names = _paths(paths)
        changed = self._git.changes(previous.commit, self.commit)
        candidates = names or sorted(changed.keys() & (previous._links.keys() | self._links.keys()))
        rows = []
        for path in candidates:
            before, after = previous._links.get(path, set()), self._links.get(path, set())
            status = changed.get(path)
            unchanged = set()
            if status:
                # Shared catalogue documents can change one record without moving the others.
                unchanged = {link for link in before & after if link.slice_digest is not None}
                before, after = before - unchanged, after - unchanged
            rows.append(self._row(path, before, after, status, unchanged_slice=bool(unchanged)))
        return self._report(rows) | {
            "previous": previous.commit,
            "previous_chart_catalogue": previous._chart_state,
            "changed_paths": len(changed),
            "unmapped_changed_paths": len(changed.keys() - (previous._links.keys() | self._links.keys())),
        }

    def _report(self, rows: list[Record]) -> Record:
        return {
            "contract": "gefi.model.financial-impact.v1",
            "repository": PRODUCT,
            "commit": self.commit,
            "scope": "static_chart_and_register_evidence",
            "chart_catalogue": self._chart_state,
            "qualification": "unverified",
            "affected_models": sorted({link["model"] for row in rows for link in row["links"] if link["model"]}),
            "paths": rows,
        }

    def _row(
        self, path: str, before: set[_Link], after: set[_Link], change: Change | None = None, *,
        unchanged_slice: bool = False,
    ) -> Record:  # fmt: skip
        # A changed slice still describes the same model and role on both sides of the comparison.
        previous = {tuple(link.describe().values()) for link in before}
        current = {tuple(link.describe().values()) for link in after}
        links = {}
        for link in before | after:
            detail = link.describe()
            identity = tuple(detail.values())
            links[identity] = detail | {"before": identity in previous, "current": identity in current}
        state = "linked" if links else "linked_slices_unchanged" if unchanged_slice else "no_link_observed"
        entry = self._entries.get(path)
        return {
            "path": path,
            "tree_entry": {"mode": entry[0], "object_id": entry[1]} if entry else None,
            "change": {"state": change[0], "before_blob": change[1], "current_blob": change[2]} if change else None,
            "state": state,
            "links": [links[key] for key in sorted(links, key=lambda key: tuple(v or "" for v in key))],
        }

    @property
    def _chart_state(self) -> str:
        return "indexed" if self._charts is not None else "unavailable"

    def gaps(self) -> Record:
        matrix = self._charts.matrix(self._evidence) if self._charts is not None else None
        gaps = [
            gap for model, held in self._evidence["models"].items()
            for gap in _model_gaps(model, held, matrix["models"] if matrix else None)
        ]  # fmt: skip
        return {
            "contract": "gefi.model.financial-evidence-gaps.v1",
            "repository": PRODUCT,
            "commit": self.commit,
            "qualification": "unverified",
            "catalogue_counts": self._evidence["counts"],
            "chart_catalogue": self._chart_state,
            "chart_counts": matrix["totals"] if matrix else None,
            "chart_families": matrix["families"] if matrix else None,
            "linked_paths": len(self._links),
            "gap_counts": dict(sorted(Counter(gap["code"] for gap in gaps).items())),
            "gaps": gaps,
            "register_problems": self._evidence["problems"],
        }


def _model_gaps(model: str, held: Record, charts: Record | None) -> list[Record]:
    gaps: list[Record] = []

    def add(code: str, action: str, **detail: Any) -> None:
        gaps.append({"model": model, "research_id": held["experiment_id"], "code": code, "action": action, **detail})

    if not held["versions"]:
        add("declaration_absent", "Product owner to confirm catalogue status or publish a declaration.")
    for route in held["routed"]:
        if route["state"] != "matches":
            add("route_needs_review", "Reconcile the routed version and the runtime's required file pins.",
                route=route["id"], reasons=route["problems"], path=route["path"])  # fmt: skip
    for key, version in held["versions"].items():
        owner = version["ownership"]["state"]
        if owner != "assigned":
            add(f"owner_{owner}", "Product owner to reconcile the exact version assignment.", version=key)
        if version["import_closure"] != "complete" or version["problems"]:
            add(
                "declaration_needs_review", "Review the declaration, exact files, imports and duplicate versions.",
                version=key, path=version["declaration"]["path"], import_closure=version["import_closure"],
                reasons=version["problems"],
            )  # fmt: skip
        trial = version["experiment_evidence"]
        if not trial or not trial["bound_to_declaration"]:
            add(
                "protocol_not_bound", "Bind validation evidence to this declaration or record its absence.", version=key
            )
        elif version["states"]["experiment"] != "passed":
            add(
                "validation_not_passed", "Review the recorded validation outcome for this version.",
                version=key, outcome=version["states"]["experiment"],
            )  # fmt: skip
    if charts is None:
        return gaps
    chart = charts.get(held["experiment_id"])
    if chart is None or chart["register_join"] != "matched":
        add("chart_identity_unresolved", "Reconcile the chart and the register identities.")
    elif chart["status"] == "recorded":
        add("chart_version_unattested", "Keep this as a recorded example until the product attests a version.")
        for name, view in chart["views"].items():
            if view["reasons"]:
                add("chart_view_unresolved", "Check the manifest and regenerate from the committed sources.",
                    view=name, reasons=view["reasons"])  # fmt: skip
            elif view["presentation_state"] != "manifest_bound":
                add("chart_presentation_unattested", "Bind the view's presentation to the product manifest.", view=name)
    elif chart["status"] != "no_chart":
        add("chart_unavailable", "Restore the recorded inputs or document a no-table reason.", reason=chart["reason"])
    return gaps


def _paths(paths: Iterable[str]) -> list[str]:
    out: set[str] = set()
    for n, value in enumerate(paths):
        path = _safe(value)
        if path is None or n >= MAX_PATHS:
            raise GefiModelError("financial_impact_path_invalid", f"select at most {MAX_PATHS} exact platform paths")
        out.add(path)
    return sorted(out)
