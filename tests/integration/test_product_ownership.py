"""Checks the ownership map against the real product at the pin. Skipped where there is no clone."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from gefi_model.cli import main
from gefi_model.plugins.typescript import read_commit
from gefi_model.profiles.typescript import SourceSet, product_context
from gefi_model.profiles.typescript.ownership import AREAS, PRODUCT_PIN, PRODUCT_REPO

CLONE = os.environ.get("GEFI_MODEL_PRODUCT_REPO")
pytestmark = [
    pytest.mark.requires_gefi,
    pytest.mark.skipif(CLONE is None, reason="GEFI_MODEL_PRODUCT_REPO is not set"),
]


@pytest.mark.parametrize("area", AREAS, ids=lambda area: area.name)
def test_every_area_exists_and_its_markers_hold(area: object) -> None:
    from gefi_model.profiles.typescript.ownership import Area

    assert isinstance(area, Area)
    clone = Path(str(CLONE))
    files = read_commit(clone, PRODUCT_PIN, tuple(path for path, _ in area.markers) or area.paths[:1])
    for path, text in area.markers:
        assert text.encode() in files[path], path


def test_the_product_context_is_established_by_its_own_source() -> None:
    files = read_commit(Path(str(CLONE)), PRODUCT_PIN, ("platform/packages/calc/src",))
    context = product_context(SourceSet(PRODUCT_REPO, PRODUCT_PIN, files, "2026-12-24T12:00:00Z"))
    assert context.central_authorization
    assert context.tenant_scoped_store


def test_review_command_reads_the_pinned_commit(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ts-review", "platform/packages/calc/src", "--clone", str(CLONE)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["commit_sha"] == PRODUCT_PIN
    assert report["integration"] == "integrated"
