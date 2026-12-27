"""The data-quality drill: it repeats, counts honestly, and names what no rule can see."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from knowledge_support import refuses

from gefi_model.knowledge.drill import KINDS, drill

STORED = Path(__file__).parents[2] / "experiments" / "adaptation" / "data-quality-drill.json"


def test_the_stored_result_can_be_made_again() -> None:
    assert json.loads(STORED.read_text(encoding="utf-8")) == drill()


@pytest.mark.parametrize("seed", [2, 3])
def test_other_numbers_give_the_same_picture(seed: int) -> None:
    """Rules look at form and identities, so the finding must not depend on the invented numbers."""
    result, stored = drill(seed), drill()
    assert result["defects"] == stored["defects"]
    assert all(result["tables"][k]["sha256"] != stored["tables"][k]["sha256"] for k in KINDS)
    assert [result[k] for k in ("status", "independent", "qualifies")] == ["simulated", False, False]


def test_good_data_passes_and_the_limits_are_named() -> None:
    result = drill()
    for harmless in ("no_defect", "whole_correction"):
        assert result["defects"][harmless]["reasons"] == []
    assert result["not_seen_by_any_rule"] == ["all_values_in_thousands", "only_the_close_corrected"]
    for name, entry in result["defects"].items():
        assert entry["found"] + entry["missed"] == entry["wrong_rows"], name


def test_the_size_is_bounded() -> None:
    refuses("drill_size_invalid", drill, each=0)
