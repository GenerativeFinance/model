"""One state of rights for every reader (issue #127). All records are invented."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from knowledge.rights_cases import CHANGES, END, FILE, NOW, OFFICER, PURPOSE, Chain, render, revoke
from knowledge.test_catalogue import cells, export, profile
from knowledge.test_datasets import A, B, Desk, ask, cell
from knowledge.test_offer import terms
from knowledge_support import H, refuses, right, source
from pydantic import ValidationError

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.catalogue import compile_catalogue
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.offer import Offer
from gefi_model.knowledge.rights import Rights, RightsState, Subject, summary


def test_the_file_for_other_sessions_is_current() -> None:
    assert FILE.read_text(encoding="utf-8") == render()
    RightsState.model_validate_json(json.dumps(json.loads(render())["example"]))


FILE_1 = ("input_view", "target_view", "brief")
"""The target view looked through this file as well and took nothing from it. A view stands on all it looked through."""


@pytest.mark.parametrize(
    ("change", "denied"),
    [
        ("nothing", {}),
        ("source_revoked", dict.fromkeys(FILE_1, "derivative_revoked")),
        ("use_denied", dict.fromkeys(FILE_1, "right_denied:commercial")),
        ("purpose_narrowed", dict.fromkeys(("input_view", "target_view", "brief"), "purpose_not_permitted")),
        ("grant_expired", dict.fromkeys(FILE_1, "right_expired:commercial")),
        ("target_corrected", {}),
        ("version_withdrawn", {}),
        ("version_terms_absent", {}),
    ],
)
def test_each_change_reaches_what_stands_on_it_and_nothing_else(change: str, denied: dict[str, str]) -> None:
    chain = Chain()
    before = chain.states()
    assert [n for n, s in before.items() if s.state != "allowed"] == ["specialist"]
    CHANGES[change](chain)
    after = chain.states()
    assert after["specialist"].state == "denied"  # Mock data qualifies nothing.
    assert {n for n, s in after.items() if s.state == "denied"} - {"specialist"} == set(denied)
    for name, reason in denied.items():
        assert any(r.startswith(reason.partition(":")[0]) for r in after[name].reasons), after[name].reasons
        assert not chain.rights.current(chain.subjects()[name][0], before[name])
    assert chain.desk.data.view(A, chain.view)[0].view_sha256  # The record of what was read stays.


def test_a_correction_of_the_target_leaves_the_input_rows() -> None:
    chain = Chain()
    kept = chain.desk.data.open(A, chain.view)
    CHANGES["target_corrected"](chain)
    assert chain.desk.data.open(A, chain.view) == kept


def test_a_kept_answer_ends_at_the_exact_moment_and_with_every_write() -> None:
    chain = Chain()
    known = chain.states()["input_view"]
    assert known.next_change == END
    chain.desk.clock.now = "2026-02-09T23:59:59Z"
    assert chain.rights.current(A, known)
    chain.desk.clock.now = END
    assert not chain.rights.current(A, known)
    chain.desk.clock.now = "2026-01-31T00:00:00Z"  # A clock that went back proves nothing.
    assert not chain.rights.current(A, known)
    chain.desk.clock.now = NOW
    assert chain.rights.current(A, known)
    chain.desk.deliver("file-x", cell("x1", entity="bank-z"), admit=False)
    assert not chain.rights.current(A, known)


def test_a_repeated_revocation_changes_nothing_more() -> None:
    chain = Chain()
    revoke(chain)
    once = chain.states()
    refuses("node_not_active", revoke, chain)
    assert chain.states() == once


def test_an_interrupted_revocation_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = Chain()
    known = chain.states()["brief"]

    def fail(*_: object) -> None:
        raise RuntimeError("stopped")

    monkeypatch.setattr(chain.desk.research, "_bump", fail)
    with pytest.raises(RuntimeError):
        revoke(chain)
    assert chain.rights.current(A, known)
    assert chain.states()["brief"] == known


def test_no_answer_mixes_two_revisions(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = Chain()
    access, subject = chain.subjects()["input_view"]
    real, writes = chain.rights._reasons, 0

    def write_after(*args: Any) -> tuple[list[str], set[str]]:
        nonlocal writes
        found: tuple[list[str], set[str]] = real(*args)
        writes += 1
        if writes == 1:
            revoke(chain)
        elif limit > writes:
            chain.desk.research.mark_unavailable("product", actor="writer")
        return found

    monkeypatch.setattr(chain.rights, "_reasons", write_after)
    limit = 0
    assert chain.rights.state(access, subject, "computation", PURPOSE).state == "denied"
    assert writes == 2


def test_a_store_that_keeps_changing_or_is_gone_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = Chain()
    access, subject = chain.subjects()["input_view"]
    known = chain.states()["input_view"]
    ticking = iter(range(100))
    real = chain.rights._heads
    monkeypatch.setattr(chain.rights, "_heads", lambda: (None, H(str(next(ticking))), None))
    found = chain.rights.state(access, subject, "computation", PURPOSE)
    assert (found.state, found.reasons) == ("unavailable", ("changed_meanwhile",))
    monkeypatch.setattr(chain.rights, "_heads", real)
    chain.desk.research.close()
    found = chain.rights.state(access, subject, "computation", PURPOSE)
    assert (found.state, found.reasons) == ("unavailable", ("store_unavailable",))
    assert not chain.rights.current(A, known)


def test_another_tenant_use_or_purpose_gets_no_answer_of_this_one() -> None:
    chain = Chain()
    known, ask_ = chain.states()["input_view"], chain.rights.state
    assert not chain.rights.current(B, known)
    stranger = {n: ask_(B, s, "computation", PURPOSE).reasons for n, (_, s) in chain.subjects().items()}
    assert stranger["input_view"] == ("view_unknown",)
    assert stranger["brief"] == ("subject_unknown",)
    missing = Subject(kind="derivative", identity="answer:no-such")
    assert ask_(B, missing, "computation", PURPOSE).reasons == ("subject_unknown",)
    view = chain.subjects()["input_view"][1]
    assert ask_(A, view, "research", PURPOSE).reasons == ("use_not_frozen",)
    assert ask_(A, view, "computation", "marketing").reasons == ("purpose_not_permitted",)
    wider = Access("importer", "tenant-a", frozenset({"marketing"}))
    assert "purpose_not_permitted" in ask_(wider, view, "computation", "marketing").reasons


def test_purposes_can_only_be_taken_away() -> None:
    chain = Chain()
    narrow = chain.desk.data.narrow
    refuses("role_not_authorized", narrow, A, "balances", frozenset())
    refuses("purposes_not_narrower", narrow, OFFICER, "balances", frozenset({PURPOSE}))
    refuses("purposes_not_narrower", narrow, OFFICER, "balances", frozenset({"marketing"}))
    refuses("dataset_unknown", narrow, OFFICER, "other", frozenset())


def test_what_stands_on_a_dataset_is_named_to_its_tenant() -> None:
    chain = Chain()
    named = chain.rights.affected(A, "balances")
    wanted = {s for n, (_, s) in chain.subjects().items() if n != "other_tenant_view"}
    assert set(named) == wanted
    refuses("dataset_unknown", chain.rights.affected, B, "balances")


def test_the_summary_tells_nothing_about_the_content() -> None:
    chain = Chain()
    text = json.dumps(summary(chain.states()["brief"]))
    assert not [w for w in ("tenant-a", "brief", "file-1", PURPOSE) if w in text]
    with pytest.raises(ValidationError):
        RightsState.model_validate(chain.states()["brief"].model_dump() | {"state": "denied"})


def test_a_withdrawal_reaches_400_specialists_and_no_kept_answer_survives() -> None:
    names = [f"SYN-{n}" for n in range(1, 401)]
    whole = compile_catalogue([export(*(cells(n) for n in names))])
    desk = Desk(integration=Integration.INTEGRATED)
    desk.research.register_source(source("product"))
    for kind in ("storage", "index", "rag"):
        desk.research.decide_right(right(kind, "product"))
    entities = tuple(f"bank-{n}" for n in range(1_000))
    desk.deliver("file-1", *(cell(f"r{n}", entity=e) for n, e in enumerate(entities)))
    desk.clock.now = NOW
    desk.data.freeze(A, "balances", ask(entities=entities), "computation")
    offer = Offer(whole, [profile(whole, model_id=n) for n in names], desk.data, tools=frozenset({"ratio_reader"}),
                  engines=frozenset({H("engine")}), terms=[terms(model_id=n) for n in names],
                  knowledge={(n, "v1"): list for n in names})  # fmt: skip
    rights = Rights(desk.data, offer)
    some = [Subject(kind="specialist", identity=f"{n}@v1") for n in names[:20]]
    known = [rights.state(A, s, "computation", PURPOSE) for s in some]
    assert {k.state for k in known} == {"allowed"}
    desk.research.revoke("source:file-1", actor="rights-officer", reason="withdrawn")
    took = []
    stale = 0
    for index in range(200):
        start = time.perf_counter()
        stale += rights.current(A, known[index % len(known)])
        took.append(time.perf_counter() - start)
    took.sort()
    start = time.perf_counter()
    assert {rights.state(A, s, "computation", PURPOSE).state for s in some} == {"denied"}
    again = (time.perf_counter() - start) / len(some)
    print(
        f"check of a kept answer p95 {took[189] * 1000:.2f} ms, new answer {again * 1000:.1f} ms, stale reads {stale}"
    )
    assert stale == 0
    assert len(rights.affected(A, "balances")) == 401
