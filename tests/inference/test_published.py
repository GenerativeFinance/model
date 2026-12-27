"""The committed records must follow from the committed inputs, and none of them may claim a qualification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gefi_model.adapters.inference.profiling import hardware, matrix, models
from gefi_model.adapters.inference.profiling.canon import check_seal, strict_loads

ROOT = Path(__file__).resolve().parents[2]


def read(name: str) -> Any:
    return strict_loads((ROOT / name).read_bytes())


def test_matrix_follows_from_the_manifests() -> None:
    stored = read("profiles/qualification-matrix.json")
    hosts = [hardware.validate(read(f"profiles/mac-mini-m5-pro-{size}g.json")) for size in (24, 48, 64)]
    assert {host["evidence_class"] for host in hosts} == {"declared"}
    rebuilt = matrix.build(
        models.validate_candidates(read("profiles/model-candidates.json")),
        hosts,
        load=stored["workload"],
        source_revision=stored["source_revision"],
    )
    assert rebuilt == stored
    assert stored["counts"]["measured"] == 0
    assert all(row["reasons"] and not row["routable"] for row in stored["rows"])


@pytest.mark.parametrize("pin", ["4583b4ff", "4a7e1480"])
def test_retrieval_is_a_published_baseline(pin: str) -> None:
    result = check_seal(read(f"eval/routes/retrieval-gefi-{pin}.json"), "gefi.model.retrieval-experiment.v1")
    assert result["exposure"] == "published"
    assert {name for name, arm in result["arms"].items() if arm["status"] == "unavailable"} == {
        name for name in result["arms"] if "embedding" in name or "reranked" in name
    }


def test_a_broken_worker_loses_no_task_under_the_rule() -> None:
    result = read("experiments/capacity/reliability.json")
    check_seal(result, "gefi.model.reliability-comparison.v1")
    for arms in result["broken_worker"].values():
        assert (arms["calm"]["lost"], arms["broken_with_rule"]["lost"]) == (0, 0)
        assert arms["broken_no_rule"]["lost"] > 0
        assert not any(arm["unsafe"] for arm in arms.values())
    assert result["decision"]["reason"] == "simulation_only"


def test_capacity_result_changes_nothing() -> None:
    result = read("experiments/capacity/simulated.json")
    check_seal(result, result["schema"])
    assert result["decision"]["decision"] == "keep_single_host"
    assert not any(item["unsafe"] for item in result["topologies"].values())
