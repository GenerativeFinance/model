"""Provenance and registration for the matched chart evaluation and installed index replay."""

from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from evaluation import chart_product_campaign as recorded
from evaluation.chart_comparison_benchmark import measure

from gefi_model.evaluation.canonical import EvalError


def test_matched_controls_share_one_population_and_separate_refusal_errors() -> None:
    report = measure(1)
    template = report["arms"]["template"]["totals"]
    retrieval = report["arms"]["retrieval_assisted_rules"]["totals"]
    assert template["questions"] == retrieval["questions"] == report["cases"] == 12
    assert template["answerable"] == retrieval["answerable"] == 8
    assert (template["accepted"], retrieval["accepted"]) == (1, 8)
    assert (template["correct_abstentions"], retrieval["correct_abstentions"]) == (2, 4)
    assert (template["unjustified_or_mismatched_refusals"], retrieval["unjustified_or_mismatched_refusals"]) == (9, 0)
    assert report["arms"]["approved_model"]["status"] == "not_run"
    assert report["qualifies"] == "nothing"


def _batch(payload: bytes) -> dict[str, Any]:
    case = recorded.RECORDINGS[0]
    path = "platform/synthetic/chart.json"
    source = {"id": "recording", "path": path, "sha256": hashlib.sha256(payload).hexdigest()}
    return {
        "commit": recorded.PRODUCT,
        "chart": case.view,
        "fields": [case.field],
        "status": "complete",
        "presentation_state": "manifest_bound",
        "axis": {"kind": case.axis, "unit": "months"},
        "identity": {"source_kind": "recorded_public_example", "model": case.model, "version": None},
        "start": 0,
        "stop": 2,
        "cells": [
            {
                "commit": recorded.PRODUCT, "chart": case.view, "model": case.model, "series": case.field,
                "row": row, "status": "verified", "role": case.role, "unit": case.display_unit,
                "value": "1.20", "source": source, "pointer": f"/rows~1~0/{row}", "order": str(6 + row),
            }
            for row in range(2)
        ],
    }  # fmt: skip


def test_recorded_chart_requires_exact_bytes_and_distinct_source_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b'{"rows/~":[1.20,"1.20"]}'
    monkeypatch.setattr(recorded, "_original", lambda repo, path: payload)
    batch = _batch(payload)
    replay = recorded.evaluate(tmp_path, recorded.RECORDINGS[0], batch)
    assert replay["verified_claims"] == 2
    assert replay["unsupported_causal_claims_rejected"] == 1
    assert replay["version"] is None

    changed = deepcopy(batch)
    changed["cells"][0]["value"] = "1.2"
    with pytest.raises(EvalError, match="chart_audit_value_changed"):
        recorded.evaluate(tmp_path, recorded.RECORDINGS[0], changed)
    changed = deepcopy(batch)
    changed["cells"][1]["pointer"] = changed["cells"][0]["pointer"]
    with pytest.raises(EvalError, match="chart_audit_locator_reused"):
        recorded.evaluate(tmp_path, recorded.RECORDINGS[0], changed)
    monkeypatch.setattr(recorded, "_original", lambda repo, path: payload + b"\n")
    with pytest.raises(EvalError, match="chart_audit_source_changed"):
        recorded.evaluate(tmp_path, recorded.RECORDINGS[0], batch)
