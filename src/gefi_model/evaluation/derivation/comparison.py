"""GF-M79 scenario-comparison-1.0.0, from scenario-comparison-1.0.0.json and scenario-comparison-model.md.

Left out because the documents do not define them: configurationSha256, comparisonManifestDigest, baselinePayload and
scenarioPayload. `display_values` gives the numbers of the two payloads that can be derived.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Sequence
from fractions import Fraction
from typing import Any

from .portfolio import Refused

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DECIMAL = re.compile(r"-?(0|[1-9][0-9]{0,17})(\.[0-9]{1,12})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_UNITS = ("currency_amount", "percent", "ratio", "count")
_RUN_KEYS = [
    "runId",
    "status",
    "numericalSemanticsId",
    "scenarioManifestId",
    "period",
    "horizonMonths",
    "currency",
    "results",
    "contributors",
    "thresholds",
]
_VERSION = "scenario-comparison-1.0.0"
_MAX_FACTS = 256


def _keys(value: Any, names: Sequence[str], field: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(names):
        raise Refused("INVALID_INPUT", field)
    return value


def _text(value: Any, pattern: re.Pattern[str], field: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise Refused("INVALID_INPUT", field)
    return value


def _whole(value: Any, low: int, high: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused("INVALID_INPUT", field)
    return int(value)


def _list(value: Any, low: int, high: int, field: str) -> list[Any]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise Refused("INVALID_INPUT", field)
    return value


def _date(value: Any, field: str) -> datetime.date:
    text = _text(value, _DATE, field)
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        raise Refused("INVALID_INPUT", field) from None


def _unique(names: list[str], code: str, field: str) -> None:
    """Input $comment: "unique/source-bound terms"."""
    if len(set(names)) != len(names):
        raise Refused(code, field)


def _check_run(run: Any, side: str) -> None:
    """inputSchema of one run, and the rule "Monetary source records require currency"."""
    _keys(run, _RUN_KEYS, side)
    for name in ("runId", "numericalSemanticsId", "scenarioManifestId"):
        _text(run[name], _ID, f"{side}.{name}")
    if run["status"] not in ("completed", "incomplete", "failed"):
        raise Refused("INVALID_INPUT", f"{side}.status")
    period = _keys(run["period"], ("start", "end"), f"{side}.period")
    if _date(period["start"], f"{side}.period.start") > _date(period["end"], f"{side}.period.end"):
        raise Refused("INVALID_INPUT", f"{side}.period")
    _whole(run["horizonMonths"], 1, 1200, f"{side}.horizonMonths")
    if run["currency"] is not None:
        _text(run["currency"], _CURRENCY, f"{side}.currency")
    metrics = []
    for line in _list(run["results"], 1, 64, f"{side}.results"):
        _keys(line, ("metric", "unit", "value"), f"{side}.results")
        metrics.append(_text(line["metric"], _ID, f"{side}.results.metric"))
        _text(line["value"], _DECIMAL, f"{side}.results.value")
        if line["unit"] not in _UNITS:
            raise Refused("INVALID_INPUT", f"{side}.results.unit")
        if line["unit"] == "currency_amount" and run["currency"] is None:
            raise Refused("CURRENCY_REQUIRED", f"{side}.currency")
    _unique(metrics, "DUPLICATE_METRIC", f"{side}.results")
    if side == "baseline":
        if run["contributors"] is not None or run["thresholds"] != []:
            raise Refused("BASELINE_ATTRIBUTION_UNSUPPORTED", side)
        return
    limits = []
    for line in _list(run["thresholds"], 0, 32, f"{side}.thresholds"):
        _keys(line, ("id", "metric", "comparison", "limit"), f"{side}.thresholds")
        limits.append(_text(line["id"], _ID, f"{side}.thresholds.id"))
        _text(line["limit"], _DECIMAL, f"{side}.thresholds.limit")
        if line["comparison"] not in ("max", "min"):
            raise Refused("INVALID_INPUT", f"{side}.thresholds.comparison")
        if _text(line["metric"], _ID, f"{side}.thresholds.metric") not in metrics:
            raise Refused("THRESHOLD_TERMS", f"{side}.thresholds.metric")
    _unique(limits, "THRESHOLD_TERMS", f"{side}.thresholds")
    if run["contributors"] is not None:
        terms = []
        for line in _list(run["contributors"], 1, 64, f"{side}.contributors"):
            _keys(line, ("id", "contribution"), f"{side}.contributors")
            terms.append(_text(line["id"], _ID, f"{side}.contributors.id"))
            _text(line["contribution"], _DECIMAL, f"{side}.contributors.contribution")
        _unique(terms, "ATTRIBUTION_TERMS", f"{side}.contributors")


def _results(run: dict[str, Any]) -> dict[str, list[str]]:
    """comparisonManifest results: metric -> [unit, value], with the spelling of the value kept."""
    return {line["metric"]: [line["unit"], line["value"]] for line in run["results"]}


def _check_pair(config: dict[str, Any]) -> None:
    """Declaration horizon and input $comment: equal context and equal metric and unit sets."""
    baseline, scenario = config["baseline"], config["scenario"]
    for name in ("numericalSemanticsId", "period", "horizonMonths", "currency"):
        if baseline[name] != scenario[name]:
            raise Refused("CROSS_RUN_MIXING", name)
    before, after = _results(baseline), _results(scenario)
    if set(before) != set(after):
        raise Refused("METRIC_SET_MISMATCH", "results")
    for metric, (unit, _) in before.items():
        if after[metric][0] != unit:
            raise Refused("UNIT_MISMATCH", metric)
    chosen, terms = config["attributionMetric"], scenario["contributors"]
    if (chosen is None and terms is not None) or (chosen is not None and chosen not in after):
        raise Refused("ATTRIBUTION_TERMS", "attributionMetric")
    facts = 3 * len(after) + len(scenario["thresholds"]) + (0 if terms is None else len(terms)) + 1
    if facts > _MAX_FACTS:
        raise Refused("GROUNDING_LIMIT", "scenario")


def _status(config: Any) -> list[str]:
    """Check the request. Return the run IDs that are not completed; an empty list means go on."""
    _keys(
        config, ("requestedAssurance", "comparisonId", "baseline", "scenario", "attributionMetric", "places"), "input"
    )
    _text(config["comparisonId"], _ID, "comparisonId")
    if config["attributionMetric"] is not None:
        _text(config["attributionMetric"], _ID, "attributionMetric")
    _whole(config["places"], 0, 12, "places")
    runs = [config["baseline"], config["scenario"]]
    _check_run(runs[0], "baseline")
    _check_run(runs[1], "scenario")
    if runs[0]["runId"] == runs[1]["runId"]:
        raise Refused("SAME_RUN", "scenario.runId")
    waiting = [str(run["runId"]) for run in runs if run["status"] != "completed"]
    if not waiting:
        _check_pair(config)
    return waiting


def _ratio(value: Fraction) -> dict[str, str]:
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}


def _relative(before: Fraction, after: Fraction) -> tuple[Fraction | None, str | None]:
    """Declaration missingValues: a zero or negative baseline or a sign reversal has no relative change."""
    if before == 0:
        return None, "zero_baseline"
    if before < 0 or after < 0:
        return None, "sign_change_or_negative_baseline"
    return (after - before) / before * 100, None


def _delta(metric: str, unit: str, before: Fraction, after: Fraction) -> dict[str, Any]:
    change = after - before
    value, reason = _relative(before, after)
    return {
        "metric": metric,
        "unit": unit,
        "kind": "delta_percentage_point" if unit == "percent" else "delta_absolute",
        "delta": _ratio(change),
        "direction": "unchanged" if change == 0 else "increase" if change > 0 else "decrease",
        "signReversal": before * after < 0,
        "relativePercentStatus": "unavailable" if value is None else "computed",
        "relativePercentReason": reason,
    }


def _breached(value: Fraction, comparison: str, limit: Fraction) -> bool:
    """A value equal to its limit is inside it (NUMERICAL-CONVENTIONS.md: "Equality is not a breach")."""
    return value > limit if comparison == "max" else value < limit


def _residual(config: dict[str, Any]) -> Fraction | None:
    """Change of the attributed metric minus the contributors (scenario-comparison-model.md: "+0.8pp residual")."""
    terms, metric = config["scenario"]["contributors"], config["attributionMetric"]
    if terms is None:
        return None
    before, after = (Fraction(_results(config[side])[metric][1]) for side in ("baseline", "scenario"))
    return after - before - sum((Fraction(line["contribution"]) for line in terms), Fraction(0))


def scenario_comparison(config: Any) -> dict[str, Any]:
    """The output object without the keys named in the module docstring."""
    head: dict[str, Any] = {
        "model": "GF-M79",
        "modelVersion": _VERSION,
        "experimentStatus": "not_run",
        "assurance": "unsupported_complete_workload",
        "sourceIdentityStatus": "caller_declared_not_registry_verified",
    }
    if isinstance(config, dict) and config.get("requestedAssurance") == "proof_required":
        return {**head, "computationStatus": "blocked", "code": "UNSUPPORTED_CAPABILITY"}
    if not isinstance(config, dict) or config.get("requestedAssurance") != "none":
        raise Refused("INVALID_INPUT", "requestedAssurance")
    waiting = _status(config)
    if waiting:
        return {
            **head,
            "computationStatus": "blocked",
            "code": "INCOMPLETE_RUN",
            "incompleteRunIds": waiting,
            "comparisonId": config["comparisonId"],
        }
    baseline, scenario = config["baseline"], config["scenario"]
    before, after = _results(baseline), _results(scenario)
    thresholds = []
    for line in scenario["thresholds"]:
        limit = Fraction(line["limit"])
        pair = tuple(
            _breached(Fraction(side[line["metric"]][1]), line["comparison"], limit) for side in (before, after)
        )
        status = {
            (False, False): "within_both",
            (False, True): "breached_in_scenario",
            (True, False): "restored_in_scenario",
            (True, True): "breached_in_both",
        }[pair[0], pair[1]]
        thresholds.append({"id": line["id"], "metric": line["metric"], "status": status})
    residual = _residual(config)
    attribution: dict[str, Any] = {"status": "unavailable", "reason": "no_decomposition_supplied"}
    if residual is not None:
        attribution = {
            "status": "reconciled" if residual == 0 else "contradictory_totals",
            "metric": config["attributionMetric"],
            "residual": _ratio(residual),
        }
    return {
        **head,
        "projectionVersion": "grounding-payload-projection-1.0.0",
        "computationStatus": "computed",
        "comparisonId": config["comparisonId"],
        "comparisonManifest": {
            "comparisonId": config["comparisonId"],
            "numericalSemanticsId": baseline["numericalSemanticsId"],
            "period": dict(baseline["period"]),
            "horizonMonths": baseline["horizonMonths"],
            "baseline": {
                "runId": baseline["runId"],
                "scenarioManifestId": baseline["scenarioManifestId"],
                "results": before,
            },
            "scenario": {
                "runId": scenario["runId"],
                "scenarioManifestId": scenario["scenarioManifestId"],
                "results": after,
            },
            "attributionMetric": config["attributionMetric"],
            "algorithmVersion": _VERSION,
        },
        "baselineRunId": baseline["runId"],
        "scenarioRunId": scenario["runId"],
        "deltas": [
            _delta(metric, unit, Fraction(value), Fraction(after[metric][1]))
            for metric, (unit, value) in before.items()
        ],
        "thresholds": thresholds,
        "attribution": attribution,
        "causalClaims": "unsupported",
    }


def show_half_even(value: Fraction, places: int) -> str:
    """Declaration rounding: half-even at `places`. Zeros are kept at the end and zero has no sign."""
    size = abs(value) * 10**places
    whole, rest = divmod(size.numerator, size.denominator)
    if 2 * rest > size.denominator or (2 * rest == size.denominator and whole % 2 == 1):
        whole += 1
    digits = str(whole).rjust(places + 1, "0")
    text = f"{digits[:-places]}.{digits[-places:]}" if places else digits
    return f"-{text}" if value < 0 and whole else text


def display_values(config: Any) -> dict[str, Any]:
    """Displayed numbers of a computed comparison. The key names are ours; compare the values as numbers."""
    if scenario_comparison(config)["computationStatus"] != "computed":
        return {}
    places = config["places"]
    before, after = _results(config["baseline"]), _results(config["scenario"])
    shown: dict[str, Any] = {name: {} for name in ("baseline", "scenario", "delta", "relativePercent", "contributor")}
    for metric in before:
        low, high = Fraction(before[metric][1]), Fraction(after[metric][1])
        relative, _ = _relative(low, high)
        shown["baseline"][metric] = show_half_even(low, places)
        shown["scenario"][metric] = show_half_even(high, places)
        shown["delta"][metric] = show_half_even(high - low, places)
        shown["relativePercent"][metric] = None if relative is None else show_half_even(relative, places)
    for line in config["scenario"]["contributors"] or []:
        shown["contributor"][line["id"]] = show_half_even(Fraction(line["contribution"]), places)
    return shown
