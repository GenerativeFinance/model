"""Experiment identity, report lineage and explained divergence.

A conclusion is blocked when any identity, right or date behind it does not hold. When nothing blocks it, the result is
still only `ready_for_human_review`, because choosing a method is a person's decision.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ..canonical import digest, load
from ..plan import instant
from ..schema import errors, require


def schemas() -> dict[str, Any]:
    from gefi_model.profiles import quant

    out: dict[str, Any] = load(quant.FOLDER / "lineage.v1.schema.json")
    return out


def experiment_digest(experiment: dict[str, Any]) -> str:
    require(experiment, schemas()["$defs"]["experiment"], "experiment")
    return digest(experiment)


def _day(text: str) -> date:
    return date.fromisoformat(text)


def check_experiment(experiment: dict[str, Any], *, now: str, use: str = "research") -> list[str]:
    found = errors(experiment, schemas()["$defs"]["experiment"])
    if found:
        return [f"schema:{item}" for item in found[:10]]
    out = []
    data, windows = experiment["dataset"], experiment["windows"]
    rights = data["rights"]
    if rights is None:
        out.append("rights_missing")
    else:
        if use not in rights["permitted_uses"]:
            out.append("use_not_permitted")
        if rights["expires_at"] is not None and instant(rights["expires_at"]) <= instant(now):
            out.append("rights_expired")
    if data["available_through"] > data["as_of"]:
        out.append("data_after_as_of")
    if data["published_through"] > data["available_through"]:
        out.append("published_after_available")
    train, test = _day(windows["train_end"]), _day(windows["test_start"])
    if not _day(windows["train_start"]) <= train or not test <= _day(windows["test_end"]):
        out.append("window_reversed")
    # A training label that ends inside the test window has already seen it.
    if train + timedelta(days=windows["label_horizon_days"] + windows["embargo_days"]) >= test:
        out.append("train_test_overlap")
    if experiment["costs"]["convention"] == "not_modelled":
        out.append("costs_not_modelled")
    return out


def check_report(
    report: dict[str, Any],
    experiment: dict[str, Any],
    runs: list[dict[str, Any]],
    *,
    now: str,
    dataset_digest: str,
    tolerance_digest: str,
    use: str = "research",
) -> dict[str, Any]:
    """`dataset_digest` and `tolerance_digest` are recomputed by the caller from the bytes it holds."""
    findings = check_experiment(experiment, now=now, use=use)
    rules = schemas()["$defs"]
    findings += [f"report_schema:{x}" for x in errors(report, rules["report"])[:10]]
    findings += [f"run_schema:{x}" for run in runs for x in errors(run, rules["run"])[:3]]
    if any(item.partition(":")[0].endswith("schema") for item in findings):
        return _result(findings, None)
    identity = digest(experiment)
    if experiment["dataset"]["digest"] != dataset_digest:
        findings.append("dataset_digest_mismatch")
    if experiment["tolerance_digest"] != tolerance_digest:
        findings.append("tolerance_changed")
    if report["experiment_digest"] != identity:
        findings.append("report_for_other_experiment")
    versions = {(m["id"], m["version"]) for m in (experiment["model"], report["model"], *(r["model"] for r in runs))}
    if len(versions) > 1:
        findings.append("mixed_model_versions")
    held = {digest(run): run for run in runs}
    if set(report["run_digests"]) != set(held):
        findings.append("run_digest_mismatch")
    if not runs:
        findings.append("no_run")
    for run in held.values():
        if run["experiment_digest"] != identity:
            findings.append("run_for_other_experiment")
        if run["state"] != "passed":
            findings.append(f"run_{run['state']}")
        if instant(run["finished_at"]) > instant(report["generated_at"]):
            findings.append("report_older_than_run")
    if len({run["output_digest"] for run in runs}) > 1:
        findings.append("replay_not_reproduced")
    if instant(report["valid_until"]) <= instant(now):
        findings.append("report_expired")
    weakest = {"demo": 0, "simulated_backtest": 1, "reproduced": 2}
    if runs and weakest[report["evidence_class"]] > min(weakest[r["evidence_class"]] for r in runs):
        findings.append("evidence_overclaimed")
    return _result(findings, identity)


def _result(findings: list[str], identity: str | None) -> dict[str, Any]:
    unique = sorted(set(findings))
    return {
        "schema": "gefi.model.quant-lineage-check.v1",
        "experiment_digest": identity,
        "findings": unique,
        "conclusion": "blocked" if unique else "ready_for_human_review",
        "production_validation": False,
    }


def _changed(left: Any, right: Any, where: str = "") -> list[str]:
    if isinstance(left, dict) and isinstance(right, dict):
        return [
            path
            for key in sorted({*left, *right})
            for path in _changed(left.get(key, "<absent>"), right.get(key, "<absent>"), f"{where}.{key}".strip("."))
        ]
    return [] if digest(left) == digest(right) else [where or "$"]


def explain(
    approved: dict[str, Any], replay: dict[str, Any], approved_output: str, replay_output: str
) -> dict[str, Any]:
    """Name what differed between two experiments. Several changes at once cannot be attributed to one of them."""
    changed = _changed(approved, replay)
    same = approved_output == replay_output
    if not changed:
        state = "reproduced" if same else "unexplained_divergence"
    elif same:
        state = "changed_without_effect"
    else:
        state = "divergence_with_one_change" if len(changed) == 1 else "divergence_not_attributable"
    return {
        "changed": changed,
        "same_output": same,
        "state": state,
        "human_method_review": state in ("unexplained_divergence", "divergence_not_attributable")
        or any(item.split(".")[0] in ("method", "windows", "costs") for item in changed),
    }
