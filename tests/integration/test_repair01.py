"""The real pilot, at the real commits. Skipped where there is no clone or no isolation."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from factories import HUMAN
from node_support import node_or_skip

from gefi_model.config import Settings
from gefi_model.controller import Controller, Journal
from gefi_model.controller.states import State
from gefi_model.errors import GefiModelError
from gefi_model.pilots.components import PilotExecutor, PilotReplay, Workbench
from gefi_model.pilots.repair import candidate_patch, execute, prepare
from gefi_model.pilots.sandbox import Sandbox
from gefi_model.pilots.spec import Pilot

CLONE = os.environ.get("GEFI_MODEL_PRODUCT_REPO")
PILOT = Path(__file__).resolve().parents[2] / "pilots" / "repair-01"


def test_the_frozen_files_match_their_digests() -> None:
    assert Pilot(PILOT).spec.pilot_id == "repair-01"


@pytest.mark.requires_gefi
@pytest.mark.skipif(CLONE is None, reason="GEFI_MODEL_PRODUCT_REPO is not set")
def test_the_historical_defect_is_repaired_up_to_the_human_decision(tmp_path: Path) -> None:
    node_or_skip()
    try:
        bench = Workbench(Pilot(PILOT), Path(str(CLONE)), Sandbox())
    except GefiModelError as error:
        pytest.skip(error.message)
    controller = Controller(Journal(tmp_path / "state.sqlite3"), Settings(), operators=frozenset({HUMAN.id}))
    view = prepare(controller, bench, HUMAN)
    assert view.plan_digest is not None
    assert view.manifest_digest is not None
    controller.authorize(view.task_id, HUMAN, view.plan_digest, view.manifest_digest)
    view = execute(controller, PilotExecutor(bench), PilotReplay(bench), candidate_patch(bench), view.task_id)
    assert view.state is State.AWAITING_HUMAN
    assert view.integration == "mock"
