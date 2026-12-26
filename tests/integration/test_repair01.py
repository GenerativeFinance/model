"""The real pilot, at the real commits. Skipped where there is no clone or no isolation."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from factories import HUMAN
from node_support import node_or_skip

from gefi_model.adapters.mocks.forge import LocalForge
from gefi_model.config import Settings
from gefi_model.controller import Controller, Journal
from gefi_model.controller.publication import PublicationDesk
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

    # The same packet as a draft in a local copy of the product, which reads the clone's objects and writes none.
    forge = LocalForge.from_commit(bench.pilot.spec.repo, bench.clone, bench.base_sha, tmp_path / "forge.git")
    desk = PublicationDesk(controller, forge)
    permit = desk.permit(view.task_id, HUMAN, packet_digest=str(view.packet_digest))
    published = desk.publish(permit)
    assert desk.publish(permit) == published
    (pull,) = forge.pulls(bench.pilot.spec.repo)
    assert (pull.draft, pull.paths) == (True, (bench.pilot.spec.writable,))
    assert controller.view(view.task_id).state is State.AWAITING_HUMAN
