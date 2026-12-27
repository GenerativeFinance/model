"""Sets of models on one host, the context that is left, and what blocks an evaluation. Declared hosts only."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from gefi_model.adapters.inference.profiling import hardware, hosting, matrix, memory
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, check_seal, strict_loads
from gefi_model.cli import main

ROOT = Path(__file__).resolve().parents[2]
PATHS = [ROOT / f"profiles/mac-mini-m5-pro-{size}g.json" for size in (24, 48, 64)]
LOAD = memory.workload()


def read(path: Path) -> Any:
    return strict_loads(path.read_bytes())


CANDIDATES = read(ROOT / "profiles/model-candidates.json")
HOSTS = [hardware.validate(read(path)) for path in PATHS]


def part(name: str, context: int = 16384) -> Record:
    model = next(m for m in CANDIDATES["models"] if m["model_id"] == name)
    size = next(a["bytes"] for a in model["artifacts"] if a["format"] == "gguf")
    return {
        "model_id": name,
        "architecture": model["architecture"],
        "weight_bytes": size,
        "context_tokens": context,
    }


def test_one_model_as_a_set_equals_its_own_plan() -> None:
    for name in ("qwen3.5-9b", "gpt-oss-20b"):
        for host in HOSTS:
            one = part(name)
            alone = memory.plan(one["architecture"], one["weight_bytes"], host, LOAD)
            together = hosting.plan_set([one], host, LOAD)
            for key in ("status", "reasons", "required_bytes", "headroom_bytes", "gpu_required_bytes"):
                assert together[key] == alone[key]


def test_a_second_model_adds_its_gpu_memory_and_no_second_system() -> None:
    a, b = part("qwen3.5-9b"), part("gpt-oss-20b")
    host = HOSTS[2]
    both, first, second = (hosting.plan_set(p, host, LOAD) for p in ([a, b], [a], [b]))
    assert both["gpu_required_bytes"] == first["gpu_required_bytes"] + second["gpu_required_bytes"]
    assert both["required_bytes"] == first["required_bytes"] + second["gpu_required_bytes"]
    cached = hosting.plan_set([a, b], host, memory.workload(prompt_cache_bytes=memory.GIB))
    assert cached["required_bytes"] == both["required_bytes"] + 2 * memory.GIB, "each runtime has its own prompt cache"


def test_the_gpu_limit_can_refuse_a_set_that_fits_in_memory() -> None:
    parts = [part("qwen3-coder-30b-a3b-instruct"), part("gpt-oss-20b")]
    small = memory.workload(os_bytes=0, editor_bytes=0, sandbox_bytes=0, margin_bytes=0)
    found = hosting.plan_set(parts, HOSTS[1], small)
    assert found["headroom_bytes"] > 0
    assert found["reasons"] == ["exceeds_gpu_wired_limit"]


def test_a_set_names_each_model_once() -> None:
    for parts in ([], [part("gpt-oss-20b"), part("gpt-oss-20b")]):
        with pytest.raises(Refusal, match="candidate_set_malformed"):
            hosting.plan_set(parts, HOSTS[0], LOAD)


def test_the_largest_context_fits_and_the_next_step_does_not() -> None:
    for name in ("qwen3.5-9b", "qwen3-coder-30b-a3b-instruct", "gpt-oss-20b"):
        one = part(name)
        for host in HOSTS:
            found = hosting.largest_context(one["architecture"], one["weight_bytes"], host, LOAD)

            def fits(tokens: int, one: Record = one, host: Record = host) -> bool:
                load = {**LOAD, "context_tokens": tokens}
                return bool(memory.plan(one["architecture"], one["weight_bytes"], host, load)["status"] == "fits")

            assert found == 0 or fits(found)
            assert not fits(found + hosting.STEP)


def test_the_published_report_follows_from_the_manifests_and_recommends_nothing() -> None:
    stored = check_seal(read(ROOT / "profiles/local-selection.json"), hosting.SELECTION_SCHEMA)
    assert hosting.selection(CANDIDATES, HOSTS) == stored
    assert (stored["recommendation"], stored["evidence_class"]) == (None, "estimate")
    for host in stored["hosts"]:
        sets = [set(item["models"]) for item in host["largest_sets"]]
        assert not any(a < b for a in sets for b in sets), "only sets that nothing can be added to"
        alone = {name for name, item in host["models"].items() if item["status"] == "fits"}
        assert set().union(*sets) <= alone


def test_the_evaluation_is_fixed_and_not_authorized() -> None:
    stored = check_seal(read(ROOT / "profiles/mlx-evaluation.json"), hosting.EVALUATION_SCHEMA)
    assert hosting.evaluation(CANDIDATES, contexts=matrix.CONTEXTS) == stored
    assert stored["authorized"] is False
    chat = {m["model_id"] for m in CANDIDATES["models"] if m["task"] == "chat"}
    assert {s["model_id"] for s in stored["subjects"]} == chat, "our MLX worker only generates text"


def test_every_blocker_is_named() -> None:
    config = hosting.evaluation(CANDIDATES, contexts=matrix.CONTEXTS)
    for host in (None, HOSTS[1]):
        found = hosting.blockers(config, CANDIDATES, host)
        for reasons in found.values():
            assert {"host_not_observed", "rights_decision_absent", "profile_not_approved"} <= set(reasons)
            assert "evaluation_cases_absent" in reasons
        assert [name for name, r in found.items() if "artifact_provenance_conflict" in r] == ["qwen3.5-9b"]
    seen = {**HOSTS[1], "evidence_class": "observed", "runtimes": []}
    seen["snapshot"] = {**seen["snapshot"], "accelerators": []}
    assert {"accelerator_missing:apple_gpu", "runtime_absent"} <= set(
        hosting.blockers(config, CANDIDATES, seen)["gpt-oss-20b"]
    )


def test_a_configuration_for_other_files_is_refused() -> None:
    config = hosting.evaluation(CANDIDATES, contexts=matrix.CONTEXTS)
    other = copy.deepcopy(CANDIDATES)
    artifact = next(a for a in other["models"][1]["artifacts"] if a["format"] == "mlx")
    artifact["revision"] = "0" * 40
    with pytest.raises(Refusal, match="evaluation_config_changed"):
        hosting.blockers(config, other, None)


def test_the_command_says_not_ready(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    assert main(["inference", "readiness", "--host", str(PATHS[1])]) == 3
    assert json.loads(capsys.readouterr().out)["ready"] is False
