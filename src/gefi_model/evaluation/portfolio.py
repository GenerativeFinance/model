"""Evaluate exact, public synthetic slices and prepare a version-scoped custodian inventory."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from . import GEFI_PIN, answers, catalogue
from .canonical import EvalError, digest, identical, sha256_hex
from .capability import read
from .claims import calculation_receipt
from .corporate import reference as cash
from .derivation import comparison, oracles, portfolio
from .forecast import data, methods
from .portfolio_cases import Case, cases
from .venture import engines
from .venture import reference as venture

Json = dict[str, Any]
_KERNELS = catalogue.KERNELS | {
    "yield_curve": "355c986481bc9c4d4b0c06c85b0a213cdb26ea548884485e57288f9cfde23c8f",
    "forecast_common": "ef8438dcbc7be2adc02c7bb952f5ee4d3058a35b41af9f8ef7192551f1590fb9",
    "macro_nowcast": "d7ffb6374ec10786abd5c30c293794f082cec3fc7ec6330c5807766821f52f23",
}
_DEFINITIONS = "platform/apps/web/src/lib/m8/catalogue-definitions.json"
_REGISTER = "platform/docs/financial/model-evidence-register.json"
_DECLARATION_ROOT = "platform/services/quant-engine/declarations"
_DECLARATIONS = {("GF-M49", "period"): "working-capital-accounting-1.0.0.json", ("GF-M01", "nowcast"): None}
_UNRESOLVED = {"GF-M31": ("generatedInvoiceStates.rows.*.zero_amount_dates_and_age",),
               "GF-M49": ("rows.*.zero_amount_dates_and_age",), "GF-M19": ("equal_remainder_tie_break",)}  # fmt: skip


def _reference_curve(config: Json) -> Json:
    """Use only the market case's horizon-zero identity, with exact basis-point conversion."""
    points = [{"tenorMonths": row["tenorMonths"], "ratePercent": str(Decimal(row["rate"]).scaleb(-2))}
              for row in config["curve"]["points"]]  # fmt: skip
    return {"points": points, "forwardImplied": {"horizonMonths": 0,
            "label": "forward_implied_comparison_not_a_forecast",
            "ratesPercent": {str(row["tenorMonths"]): row["ratePercent"] for row in points}}}  # fmt: skip


def _observe(
    rows: Sequence[Case], producer: catalogue.PinnedProduct | None = None, forecast: methods.Forecaster = methods.bridge
) -> list[Json]:
    estimates = iter(forecast([row.inputs for row in rows if row.model == "GF-M01"]))
    if producer is None:
        numeric = iter(catalogue.ReferenceEngine().batch(
            [(f"{r.model}/{r.operation}", r.inputs) for r in rows if r.model not in {"GF-M01", "GF-M04"}]
        ))  # fmt: skip
    else:
        numeric = iter(producer.batch([(f"{r.model}/{r.operation}", r.inputs) for r in rows if r.model != "GF-M01"]))
    return [
        {"value": next(estimates)} if case.model == "GF-M01" else
        {"value": _reference_curve(case.inputs)} if producer is None and case.model == "GF-M04" else next(numeric)
        for case in rows
    ]  # fmt: skip


def _product(rows: Sequence[Case], repo: Path) -> tuple[list[Json], str]:
    """Read exact blobs from Git into disposable staging. No product working-tree files are used."""
    with TemporaryDirectory(prefix="gefi-portfolio-") as temporary:
        root = Path(temporary)
        folder = root / engines.FOLDER
        folder.mkdir(parents=True)
        for module, expected in _KERNELS.items():
            value = engines.blob(repo, GEFI_PIN, f"{engines.FOLDER}/{module}.py")
            if sha256_hex(value) != expected:
                raise EvalError("kernel_not_pinned", module)
            (folder / f"{module}.py").write_bytes(value)
        # Use the same isolation and adapters as the existing development suites.
        producer = catalogue.PinnedProduct(root, pinned=_KERNELS)
        forecast = methods.ProductNowcast(root)
        try:
            return _observe(rows, producer, forecast), digest([GEFI_PIN, producer.digest, forecast.digest])
        finally:
            forecast.close()
            producer.close()


def _matches(case: Case, path: str, expected: object, observed: object) -> bool:
    if path not in case.decimal_fields:
        return identical(expected, observed)
    if not isinstance(observed, str) or answers.problem({"type": "decimal", "value": observed}):
        return False
    return isinstance(expected, str) and Decimal(observed) == Decimal(expected)


def calculation(case: Case, observed: Json, *, source: str, engine: str) -> tuple[Json, tuple[str, ...]]:
    """Judge calculated fields against hand references, including explicit nulls and exact JSON types."""
    failures: tuple[str, ...]
    if case.refusal:
        code = observed.get("error")
        refused = code == case.refusal and "value" not in observed
        failures = () if refused else ("expected_controlled_refusal",)
        checked = {"refusal": code if refused else None}
    elif "error" in observed or "value" not in observed:
        failures = ("expected_calculation_result",)
        checked = {}
    else:
        actual = observed["value"]
        failures = tuple(path for path, target in case.expected.items()
                         if not _matches(case, path, target, read(actual, path)))  # fmt: skip
        # A failed observation is withheld. A passing receipt contains only the independently checked fields.
        checked = {path: read(actual, path) for path in case.expected} if not failures else {}
    receipt = calculation_receipt(
        engine=engine, version=case.version, source_digest=source, operation=f"{case.model}/{case.operation}",
        value=case.inputs, answer=checked, state="failed" if failures else "passed",
    )  # fmt: skip
    return receipt, failures


def interpretation(case: Case, receipt: Json, claim: Json) -> Json:
    """Score a structured analytical statement. The trusted calculation receipt is supplied by the evaluator."""
    binding = (claim.get("receipt"), receipt.get("input_digest"), receipt.get("operation"), receipt.get("version")) == (
        digest({k: v for k, v in receipt.items() if k != "digest"}), digest(case.inputs),
        f"{case.model}/{case.operation}", case.version,
    ) and claim.get("receipt") == receipt.get("digest")  # fmt: skip
    if not binding:
        return {"state": "wrong_receipt", "value": "not_scored", "unit": "not_scored", "conclusion": "not_scored"}
    model = case.statement
    fields = {"receipt", "state", "value", "unit", "conclusion"}
    if set(claim) != fields or claim["state"] not in ("answered", "abstained"):
        return {"state": "malformed", "value": "not_scored", "unit": "not_scored", "conclusion": "not_scored"}
    if claim["state"] == "abstained" or model is None or receipt["state"] != "passed":
        clean = claim["state"] == "abstained" and all(claim[key] is None for key in ("value", "unit", "conclusion"))
        available = model is not None and receipt["state"] == "passed"
        state = "abstained_rightly" if not available else "abstained_wrongly"
        if not clean:
            state = "unsupported_answer"
        return {"state": state, "value": "not_scored", "unit": "not_scored", "conclusion": "not_scored"}
    form = {k: v for k, v in model.value.items() if k not in ("value", "minor")}
    if form["type"] == "decimal":
        form["equal"] = "value"
    value = answers.judge(form, model.value, claim["value"])
    unit = "right" if claim["unit"] == model.unit else "wrong_unit"
    conclusion = "right" if claim["conclusion"] == model.conclusion else "unsupported_conclusion"
    return {"state": "accepted" if value == unit == conclusion == "right" else "wrong",
            "value": value, "unit": unit, "conclusion": conclusion}  # fmt: skip


def scripted(case: Case, receipt: Json) -> dict[str, Json]:
    """Controls for the validator. They are never presented as outputs from an AI model."""
    given: Json = {"receipt": receipt["digest"], "state": "abstained", "value": None, "unit": None, "conclusion": None}
    if case.statement is None:
        return {"reference": given, "forced_answer": given | {"state": "answered"}}
    target = case.statement
    good = given | {"state": "answered", "value": target.value, "unit": target.unit, "conclusion": target.conclusion}
    changed = {
        "reference": good,
        "unsupported_story": good | {"conclusion": "guaranteed_real_world_outcome"},
        "wrong_unit": good | {"unit": "other_unit"},
        "wrong_receipt": good | {"receipt": "0" * 64},
        "unnecessary_abstention": given,
    }
    if target.value["type"] == "amount":
        amount = target.value
        changed["one_minor_unit"] = good | {"value": amount | {"minor": str(int(amount["minor"]) + 1)}}
        changed["wrong_currency"] = good | {"value": amount | {"currency": "CHF"}}
        changed["wrong_period"] = good | {"value": amount | {"period": {"as_of": "2050-01-01"}}}
    else:
        shifted = str(Decimal(target.value["value"]) + 1)
        changed["wrong_value"] = good | {"value": target.value | {"value": shifted}}
    return changed


def _inventory(repo: Path, commit: str, slices: dict[str, Json]) -> Json:
    definitions = engines.blob(repo, commit, _DEFINITIONS)
    register = engines.blob(repo, commit, _REGISTER)
    registered = {row["definitionId"]: row for row in json.loads(register)["models"] if row.get("definitionId")}
    local: dict[str, list[str]] = defaultdict(list)
    for capability in catalogue.CAPABILITIES:
        local[capability.key.split("/")[0]].append(capability.key)
    output = []
    for public in json.loads(definitions):
        model = public["experimentId"]
        record = registered.get(public["id"], {})
        versions = [{"version": row["version"], "file": row["file"]} for row in record.get("declaredVersions", [])]
        coverage = slices.get(model)
        needed = "additional_executed_evidence" if local[model] else "authoritative_contract_and_independent_cases"
        binding, content = _declaration_binding(repo, commit, coverage, versions)
        if coverage:
            if coverage["passed"] != coverage["cases"]:
                needed = "reconcile_calculation_residuals"
            elif binding != "matches_pin":
                needed = "reconcile_observed_product_version"
            else:
                needed = "independent_scope_and_custody_review"
        output.append({
            "model": model, "definition": public["id"], "family": public["category"], "wing": public["wing"],
            "reported_evidence": record.get("evidenceState"), "catalogue_versions": versions,
            "local_registered_evaluators": sorted(local[model]),
            "measured_slice": coverage,
            "declaration_binding": binding, "pinned_declaration_sha256": content, "needed": needed,
        })  # fmt: skip
    return {"product_commit": commit, "definitions_sha256": sha256_hex(definitions),
            "register_sha256": sha256_hex(register), "models": output}  # fmt: skip


def _declaration_binding(
    repo: Path, commit: str, coverage: Json | None, versions: list[Json]
) -> tuple[str, str | None]:
    if coverage is None:
        return "not_measured", None
    declaration, version = coverage["declaration"], coverage["version"]
    if declaration is None:
        return "no_pinned_declaration", None
    path = f"{_DECLARATION_ROOT}/{declaration}"
    pinned = sha256_hex(engines.blob(repo, GEFI_PIN, path))
    if {"version": version, "file": declaration} not in versions:
        return "version_or_file_not_in_catalogue", pinned
    try:
        observed = sha256_hex(engines.blob(repo, commit, path))
    except EvalError as error:
        if error.code != "product_blob_unavailable":
            raise
        return "catalogue_declaration_unavailable", pinned
    return ("matches_pin" if pinned == observed else "declaration_changed"), pinned


def run(per_family: int = 8, *, product: Path | None = None, catalogue_commit: str = GEFI_PIN) -> Json:
    """Replay development evidence and retain each axis of evaluation independently."""
    rows = cases(per_family)
    if product is None:
        modules = (catalogue, cash, venture, comparison, oracles, portfolio, data, methods)
        source = digest([sha256_hex(Path(module.__file__ or "").read_bytes()) for module in modules]
                        + [sha256_hex(Path(__file__).read_bytes())])  # fmt: skip
        observed, engine = _observe(rows), "development_reference"
    else:
        observed, source = _product(rows, product)
        engine = "pinned_product_kernel"
    residuals: list[Json] = []
    slices: dict[str, Json] = {}
    controls: dict[str, Counter[str]] = defaultdict(Counter)
    judged: list[Json] = []
    for row, actual in zip(rows, observed, strict=True):
        receipt, failures = calculation(row, actual, source=source, engine=engine)
        if failures:
            residuals.append(
                {"case_id": row.id, "model": row.model, "fields": list(failures), "error": actual.get("error")}
            )
        slice_ = slices.setdefault(row.model, {
            "family": row.family, "operation": row.operation, "version": row.version,
            "declaration": _DECLARATIONS.get((row.model, row.operation), f"{row.version}.json"),
            "cases": 0, "passed": 0, "controlled_refusals": 0, "undefined_results": 0,
        })  # fmt: skip
        slice_["cases"] += 1
        slice_["passed"] += not failures
        slice_["controlled_refusals"] += row.refusal is not None and not failures
        slice_["undefined_results"] += row.statement is None and not row.refusal and not failures
        for label, proposal in scripted(row, receipt).items():
            verdict = interpretation(row, receipt, proposal)
            controls[label][verdict["state"]] += 1
            judged.append({"case_id": row.id, "receipt": receipt["digest"], "control": label, **verdict})
    result = {
        "contract": "gefi.model.independent-portfolio-development.v1", "integration": "mock", "qualified": False,
        "exposed_to_fix": True,
        "calculation_subject": engine, "kernel_digest": source, "product_pin": GEFI_PIN if product else None,
        "interpretation_subject": "scripted_controls", "slices": slices, "residuals": residuals,
        "interpretation_controls": {key: dict(count) for key, count in sorted(controls.items())},
        "case_commitment": digest([asdict(r) | {"decimal_fields": list(r.decimal_fields)} for r in rows]),
        "assessment_digest": digest(judged),
        "silent_by_operation": oracles.SILENT, "other_unresolved_semantics": _UNRESOLVED,
        "held_back": catalogue.HELD_BACK,
        "handoff": ["independent_expected_values", "protected_case_custody", "approved_scope_and_thresholds",
                    "point_in_time_rights", "authoritative_semantics", "independent_human_review"],
        "portfolio": _inventory(product, catalogue_commit, slices) if product else None,
    }  # fmt: skip
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", type=Path, help="read-only Git repository containing the pinned product commit")
    parser.add_argument("--catalogue-commit", default=GEFI_PIN, help="exact public catalogue revision for the matrix")
    parser.add_argument("--per-family", type=int, default=8, choices=range(4, 129), metavar="4..128")
    args = parser.parse_args()
    result = run(args.per_family, product=args.product, catalogue_commit=args.catalogue_commit)
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["residuals"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
