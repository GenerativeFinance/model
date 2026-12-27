"""One tenant, one version, one purpose (issues #35, #36 and #43). Every record is invented."""

from __future__ import annotations

from typing import Any

import pytest
from knowledge.test_catalogue import ONE, profile
from knowledge.test_datasets import ALL, A, Desk, ask, cell
from knowledge_support import FAR, H, refuses, right, source

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.offer import Offer

NOW, SOON, WHO = "2026-01-20T00:00:00Z", "2026-02-01T00:00:00Z", ("tenant-a", "SYN-1", "v1", "credit_review")


@pytest.fixture
def desk() -> Desk:
    found = Desk(integration=Integration.INTEGRATED)
    found.research.register_source(source("product"))
    for kind in ALL:
        found.research.decide_right(right(kind, "product"))
    found.deliver("file-1", cell("r1"), expires_at=SOON)
    found.clock.now = NOW
    found.data.freeze(A, "balances", ask(), "computation")
    return found


def offer(desk: Desk, **over: Any) -> Offer:
    fields: dict[str, Any] = {"tools": frozenset({"ratio_reader"}), "engines": frozenset({H("engine")}), **over}
    return Offer(ONE, [profile(ONE)], desk.data, **fields)


def test_only_the_asked_tenant_version_purpose_and_time_get_an_answer(desk: Desk) -> None:
    ready = offer(desk)
    assert ready.problems(*WHO, NOW) == []
    assert ready.problems("tenant-b", *WHO[1:], NOW) == ["dataset_not_admitted"]
    assert ready.problems(*WHO[:3], "marketing", NOW) == ["dataset_not_admitted"]
    for unknown in (("SYN-9", "v1"), ("SYN-1", "v2")):
        assert ready.problems("tenant-a", *unknown, "credit_review", NOW) == ["profile_unknown"]
    for other in ("2026-01-10T00:00:00Z", "2026-01-20T00:02:00Z"):
        assert ready.problems(*WHO, other) == ["asked_for_another_time"]
    assert offer(desk, engines=frozenset()).problems(*WHO, NOW) == ["engine_not_registered"]
    refuses("profile_repeated", Offer, ONE, [profile(ONE)] * 2, desk.data, tools=frozenset(), engines=frozenset())


def test_the_dates_and_the_revision_name_every_change(desk: Desk) -> None:
    ready = offer(desk)
    assert ready.changes() == (SOON, FAR)
    before = ready.revision()
    assert before == offer(desk).revision() != offer(desk, tools=frozenset()).revision()
    desk.clock.now = SOON
    assert ready.problems(*WHO, SOON) == ["dataset_not_admitted"]
    assert ready.revision() == before
    desk.research.revoke("source:product", actor="rights-officer", reason="withdrawn")
    assert ready.problems(*WHO, SOON)[0] == "source_revoked"
    assert ready.revision() != before
    held = ready.revision()
    desk.deliver("file-2", cell("r2"), admit=False)
    assert ready.revision() != held
