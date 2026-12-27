"""Collects the records about GF-M38 from a product checkout: the reconciliation, and the dossier made from it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import catalogue
from .canonical import digest, strict_loads
from .derivation.oracles import SILENT
from .evidence import bind
from .specialist import dossier as document
from .specialist import pack as release_pack
from .specialist import reconcile, rehearsal, runway, studies
from .venture import engines, runner
from .venture.compose import seal

Json = dict[str, Any]
SWEEP = 100
"""Generated inputs for each capability, next to the committed cases. The seed is in the dataset."""


def _calculated(product: Path, commit: str) -> tuple[Json, list[Json]]:
    engines.pinned_at(product, commit, catalogue.KERNELS)
    engine = catalogue.PinnedProduct(product)
    try:
        reports = catalogue.run(engine, sweep=SWEEP)["reports"]
    finally:
        engine.close()
    return bind(reports, catalogue.CAPABILITIES, commit=commit, kernels=catalogue.KERNELS), reports


def reconciled(product: Path, view: Json, *, at: str) -> Json:
    evidence, _ = _calculated(product, view["source"]["commit"])
    return reconcile.reconcile(studies.report(view), evidence, models=view["models"], now=at)


def _refused(reports: list[Json]) -> list[Json]:
    """The inputs of the committed GF-M38 cases that have to be turned away, and whether they were."""
    item = next(c for c in catalogue.CAPABILITIES if c.model == document.SUBJECT)
    states = {c["case_id"]: c["state"] for r in reports if r["capability"] == item.key for c in r["cases"]}
    return [
        {"case_id": c["case_id"], "refused_with": c["expected"]["error"], "state": states[c["case_id"]]}
        for c in catalogue.dataset(item).cases
        if "error" in (c.get("expected") or {})
    ]


def dossier(product: Path, view: Json, *, at: str) -> Json:
    commit = view["source"]["commit"]
    evidence, reports = _calculated(product, commit)
    company = seal(runner.load_cases()["manifest"])
    engine = engines.ProductEngine(product)
    try:
        pack = runway.assemble(company, engine, view, workspace=company["workspace"], engine_commit=commit)
        runway.replay(pack, company, engine, view, workspace=company["workspace"])
    finally:
        engine.close()
    faults = runner.faults(product)
    register = strict_loads(engines.blob(product, commit, "platform/security/release-gates.json"))
    rehearsed = rehearsal.packs(rehearsal.book())["g1"]
    return document.assemble(
        pack=pack,
        pack_blockers=runway.blockers(pack),
        evidence=evidence,
        reconciliation=reconcile.reconcile(studies.report(view), evidence, models=view["models"], now=at),
        refused_cases=_refused(reports),
        faults={"state": faults["state"], "digest": digest(faults)},
        gates=release_pack.readiness(register, rehearsed, now=at),
        rehearsal=rehearsal.second_operator(),
        silent=SILENT,
    )
