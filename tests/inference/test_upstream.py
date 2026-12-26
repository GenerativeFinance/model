"""Agreement with GeFi INT-09 in a read-only checkout. Skipped unless GEFI_MODEL_PRODUCT_REPO names one."""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference.profiling import canon, memory, models
from gefi_model.routing import gate

CHECKOUT = os.environ.get("GEFI_MODEL_PRODUCT_REPO", "")
pytestmark = [pytest.mark.requires_gefi, pytest.mark.skipif(not CHECKOUT, reason="GEFI_MODEL_PRODUCT_REPO is not set")]


@pytest.fixture
def upstream() -> Iterator[Any]:
    root = str(Path(CHECKOUT) / "platform" / "ci")
    sys.path.insert(0, root)
    try:
        yield lambda name: importlib.import_module(f"intelligence.{name}")
    finally:
        sys.path.remove(root)


def test_digests(upstream: Any) -> None:
    common = upstream("local_runtime.common")
    for value in ({"b": [1, None, True], "a": "é\n"}, {}, {"n": -(2**40)}):
        assert canon.canonical(value) == common.canonical(value)
        assert canon.digest("gefi.x.v1", value) == common.digest("gefi.x.v1", value)


def test_entry_is_accepted_with_the_same_weight_identity(upstream: Any) -> None:
    registry, entry = upstream("local_runtime.registry"), s.entry()
    converted = models.to_upstream(entry)
    registry.validate_entry(converted)
    assert registry.weight_digest(converted) == models.weight_digest(entry)


def test_cache_estimate_for_a_uniform_model(upstream: Any) -> None:
    """INT-09 knows one uniform KV cache. For such a model both estimates must give the same bytes."""
    budget = upstream("local_runtime.budget")
    profile = {
        "schema": "gefi.intel-local.budget-profile.v1",
        "source": "assumed",
        "pool": "unified",
        "context_tokens": 4096,
        "concurrency": 1,
        "kv_bytes_per_element": 2,
        "runtime_fixed_bytes": 0,
        "per_sequence_scratch_bytes": 0,
        "os_reserve_bytes": 0,
    }
    entry = models.to_upstream(s.entry())
    fixtures = Path(CHECKOUT) / "platform/ci/intelligence/local_runtime/fixtures/hardware"
    snapshots = [canon.strict_loads(path.read_bytes()) for path in sorted(fixtures.glob("*.json"))]
    snapshot = next(item for item in snapshots if item["memory"]["kind"] == "unified")
    result = budget.estimate(entry, snapshot, profile)
    assert result["memory_bytes"]["kv_cache"] == memory.cache_bytes(s.ARCHITECTURE, 4096)


def test_sign_test(upstream: Any) -> None:
    paired = upstream("continual_adaptation.paired")
    for wins, losses in ((0, 0), (5, 0), (9, 2), (3, 3), (1, 8)):
        assert gate.sign_test(wins, losses) == paired._sign_test(wins, losses)
