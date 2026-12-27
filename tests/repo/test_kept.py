"""A kept brief is used only while the owner of the sources says so. Invented sources and rights, integration: mock.

`Owner` answers in the form of `gefi.model.rights-state.v1`, as pull request 144 describes it at `242ea92`. That code is
not on main, so nothing here runs against the real store.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from repo.research_cases import NOW, library_document

from gefi_model.errors import GefiModelError
from gefi_model.retrieval.kept import KeptError, Shelf, access_digest
from gefi_model.retrieval.research import Library, Scope

DESK, DEAL = Scope("desk", NOW, NOW), Scope("deal-team", NOW, NOW)
REVENUE = "What was Harbor revenue for fiscal 2025?"
AT = "2026-12-20T10:00:00Z"


class Owner:
    """One revision for all stores, like the owner's: any write makes every kept state ask again."""

    def __init__(self) -> None:
        self.head, self.asked = "a" * 64, 0
        self.change: str | None = None
        self.answer: dict[tuple[str, str], tuple[str, list[str]]] = {}
        self.down = False
        self.edit: Callable[[dict[str, Any]], Any] = lambda row: row
        self.now = NOW
        self.needed: list[str] = []

    def state(self, tenant: str, purpose: str, name: str, clearances: frozenset[str]) -> Mapping[str, Any]:
        if self.down:
            raise GefiModelError("store_unavailable", "down")
        self.asked += 1
        state, reasons = self.answer.get((tenant, name), ("allowed", []))
        if state == "allowed" and not clearances.issuperset(self.needed):
            state, reasons = "denied", ["field_restricted"]
        row = {
            "contract": "gefi.model.rights-state.v1", "tenant": tenant, "purpose": purpose, "use": "retrieval",
            "subject": {"kind": "derivative", "identity": f"answer:{name}"}, "state": state, "reasons": reasons,
            "catalogue_sha256": None, "research_head": self.head, "data_head": self.head, "evaluated_at": self.now,
            "next_change": self.change, "integration": "mock",
            "needed_clearances": self.needed if state == "allowed" else [],
        }  # fmt: skip
        return self.edit(row) or row

    def current(self, state: Mapping[str, Any], clearances: frozenset[str]) -> bool:
        if self.down:
            raise GefiModelError("store_unavailable", "down")
        return bool(state["research_head"] == self.head)

    def write(self) -> None:
        self.head = "b" * 64 if self.head == "a" * 64 else "a" * 64


@pytest.fixture
def owner() -> Owner:
    return Owner()


@pytest.fixture
def library() -> Library:
    return Library.load(library_document())


@pytest.fixture
def shelf(library: Library, owner: Owner) -> Shelf:
    return Shelf(library, owner.state, owner.current)


def _code(shelf: Shelf, name: str, scope: Scope = DESK, purpose: str = "credit_review") -> str:
    with pytest.raises(KeptError) as caught:
        shelf.read(name, scope, purpose)
    assert "harbor" not in str(caught.value).lower()
    return caught.value.code


def test_a_kept_brief_is_used_again_without_asking_for_the_state(shelf: Shelf, library: Library, owner: Owner) -> None:
    brief = library.brief(REVENUE, DESK)
    name = shelf.keep(brief, DESK, "credit_review")
    for _ in range(3):
        assert shelf.read(name, DESK, "credit_review") == brief
    assert owner.asked == 1
    owner.write()  # somebody else's write: the answer is the same, but it has to be asked for
    assert shelf.read(name, DESK, "credit_review") == brief
    assert owner.asked == 2


def test_a_withdrawal_ends_every_kept_use(shelf: Shelf, library: Library, owner: Owner) -> None:
    name = shelf.keep(library.brief(REVENUE, DESK), DESK, "credit_review")
    owner.answer["desk", name] = ("denied", ["derivative_revoked"])
    owner.write()
    assert _code(shelf, name) == "rights_denied"
    del owner.answer["desk", name]
    owner.write()
    # A right that comes back does not bring back a copy. The brief has to be made again.
    assert _code(shelf, name) == "not_kept"


def test_another_tenant_or_purpose_finds_nothing(shelf: Shelf, library: Library) -> None:
    name = shelf.keep(library.brief(REVENUE, DESK), DESK, "credit_review")
    assert _code(shelf, name, DEAL) == _code(shelf, "0" * 64, DEAL) == "not_kept"
    assert _code(shelf, name, purpose="marketing") == "not_kept"
    # The same question of two tenants gives two briefs, and one refusal leaves the other alone.
    other = shelf.keep(library.brief(REVENUE, DEAL), DEAL, "credit_review")
    assert other != name
    assert [r["state"] for r in shelf.recheck("deal-team", "credit_review", NOW)] == ["usable"]


def test_a_private_source_never_reaches_the_other_tenant(shelf: Shelf, library: Library) -> None:
    question = "What is the Quill offer price?"
    name = shelf.keep(library.brief(question, DEAL), DEAL, "deal")
    assert "57.25" in str(shelf.read(name, DEAL, "deal"))
    mine = library.brief(question, DESK)
    assert mine["failure"]["code"] == "no_supporting_source"
    assert "Quill offer price is" not in str(mine)
    with pytest.raises(GefiModelError, match="brief_other_workspace"):
        shelf.keep(shelf.read(name, DEAL, "deal"), DESK, "deal")


def test_no_answer_is_neither_a_yes_nor_a_no(shelf: Shelf, library: Library, owner: Owner) -> None:
    name = shelf.keep(library.brief(REVENUE, DESK), DESK, "credit_review")
    owner.down = True
    assert _code(shelf, name) == "rights_unavailable"
    assert shelf.recheck("desk", "credit_review", NOW)[0]["state"] == "unavailable"
    owner.down = False
    assert shelf.read(name, DESK, "credit_review")["status"] == "answered"
    owner.answer["desk", name] = ("unavailable", ["changed_meanwhile"])
    owner.write()
    assert _code(shelf, name) == "rights_unavailable"
    assert len(shelf) == 1


def test_the_state_ends_at_its_next_change_even_if_the_host_forgets(
    shelf: Shelf, library: Library, owner: Owner
) -> None:
    owner.change = AT
    name = shelf.keep(library.brief(REVENUE, DESK), DESK, "credit_review")
    owner.answer["desk", name] = ("denied", ["permission_expired"])
    assert shelf.read(name, DESK, "credit_review")
    owner.now = AT
    owner.change = None
    assert _code(shelf, name, Scope("desk", NOW, AT)) == "rights_denied"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"tenant": "deal-team"}, "rights_of_another_subject"),
        ({"purpose": "marketing"}, "rights_of_another_subject"),
        ({"use": "research"}, "rights_of_another_subject"),
        ({"subject": {"kind": "derivative", "identity": "answer:" + "0" * 64}}, "rights_of_another_subject"),
        ({"subject": {"kind": "view", "identity": "x"}}, "rights_of_another_subject"),
        ({"contract": "gefi.model.rights-state.v2"}, "rights_of_another_subject"),
        ({"state": "allowed", "reasons": ["right_missing"]}, "rights_denied"),
        ({"state": "Allowed"}, "rights_denied"),
        ({"evaluated_at": "2026-12-01T00:00:00Z"}, "rights_unavailable"),
        ({"next_change": "2026-12-19T00:00:00Z"}, "rights_unavailable"),
        ({"evaluated_at": "yesterday"}, "rights_malformed"),
        ({"subject": None}, "rights_malformed"),
    ],
)
def test_an_answer_about_something_else_keeps_nothing(
    shelf: Shelf, library: Library, owner: Owner, change: dict[str, Any], code: str
) -> None:
    owner.edit = lambda row: row.update(change)
    with pytest.raises(KeptError) as caught:
        shelf.keep(library.brief(REVENUE, DESK), DESK, "credit_review")
    assert (caught.value.code, len(shelf)) == (code, 0)


def test_a_new_revision_removes_the_brief_although_the_rights_are_fine(owner: Owner) -> None:
    document = library_document()
    later = [r for r in document["revisions"] if (r["source_id"], r["revision"]) == ("harbor-10k", "r2")]
    before = copy.deepcopy(document)
    before["revisions"] = [r for r in document["revisions"] if r not in later]
    library = Library.load(before)
    shelf = Shelf(library, owner.state, owner.current)
    first = shelf.keep(library.brief(REVENUE, DESK), DESK, "credit_review")
    lease = shelf.keep(library.brief("How are lease liabilities discounted?", DESK), DESK, "credit_review")
    library.revisions = Library.load(document).revisions
    found = {r["brief_sha256"]: r for r in shelf.recheck("desk", "credit_review", NOW)}
    assert (found[first]["state"], found[first]["reason"]) == ("removed", "brief_not_current")
    assert found[lease]["state"] == "usable"


def test_the_shelf_is_bounded_and_drops_the_oldest_use(library: Library, owner: Owner) -> None:
    shelf = Shelf(library, owner.state, owner.current, limit=2)
    questions = (REVENUE, "How are lease liabilities discounted?", "What was smelter utilisation?")
    names = [shelf.keep(library.brief(q, DESK), DESK, "p") for q in questions]
    assert len(shelf) == 2
    assert _code(shelf, names[0], purpose="p") == "not_kept"
    with pytest.raises(KeptError, match="limit_invalid"):
        Shelf(library, owner.state, owner.current, limit=0)


def test_the_record_of_access_names_nobody(owner: Owner) -> None:
    one, two = owner.state("desk", "p", "0" * 64, frozenset()), owner.state("deal-team", "q", "1" * 64, frozenset())
    assert access_digest(one) == access_digest(two)
    owner.write()
    assert access_digest(owner.state("desk", "p", "0" * 64, frozenset())) != access_digest(one)


def test_a_reader_without_the_clearance_gets_nothing_and_takes_nothing_away(library: Library, owner: Owner) -> None:
    """One shelf, two readers of the same tenant and purpose."""
    shelf, cleared, purpose = Shelf(library, owner.state, owner.current), frozenset({"deal_terms"}), "credit_review"
    owner.needed = ["deal_terms"]
    brief = library.brief(REVENUE, DESK)
    with pytest.raises(KeptError) as caught:
        shelf.keep(brief, DESK, purpose)
    assert (caught.value.code, len(shelf)) == ("reader_not_cleared", 0)
    name = shelf.keep(brief, DESK, purpose, cleared)
    for _ in range(2):  # With the state that was kept, and after a write that makes the owner answer anew.
        assert _code(shelf, name) == "reader_not_cleared"
        assert shelf.read(name, DESK, purpose, cleared) == brief
        owner.write()
    # Also when the owner forgets to refuse and only names the clearance.
    owner.edit = lambda row: row.update(state="allowed", reasons=[], needed_clearances=["deal_terms"])
    assert _code(shelf, name) == "reader_not_cleared"
    # A document of the older form does not say what is needed.
    owner.edit = lambda row: {k: v for k, v in row.items() if k != "needed_clearances"}
    with pytest.raises(KeptError) as caught:
        shelf.read(name, DESK, purpose, cleared)
    assert caught.value.code == "rights_malformed"
