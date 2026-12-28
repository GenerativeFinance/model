"""Financial names, formulas, units, admission by the owner, and revisions. Synthetic, integration: mock."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from repo import finance_cases, frozen_cases
from repo.research_cases import NOW

from gefi_model.errors import GefiModelError
from gefi_model.retrieval.evaluate import research
from gefi_model.retrieval.research import Library, Relation, ResearchError, Scope, model_links, render
from gefi_model.retrieval.terminology import CONCEPTS, common_unit, concepts, formula_lines, read

DESK = Scope("desk", NOW, NOW)


class Owner:
    """What `release_terms` of the knowledge store answers. A test changes it between two calls."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.rows = {
            (r["source_id"], r["revision"]): {
                **{k: r[k] for k in ("source_id", "revision", "sha256", "known_at", "fresh_until", "read_until")},
                "workspace": None, "withdrawn_at": None, "problems": [],
            }
            for r in document["revisions"]
        }  # fmt: skip

    def __call__(self, source_id: str, revision: str) -> dict[str, Any]:
        if (source_id, revision) not in self.rows:
            raise GefiModelError("source_unknown", source_id)
        return self.rows[source_id, revision]


@pytest.fixture
def document() -> dict[str, Any]:
    return finance_cases.library_document()


@pytest.fixture
def library() -> Library:
    return finance_cases.library()


def test_names_for_one_thing_meet_and_neighbours_stay_apart() -> None:
    assert concepts("The CVaR, or expected-shortfall") == ["conceptexpectedshortfall"] * 2
    assert concepts("conditional value at risk") == ["conceptexpectedshortfall"]  # not value at risk
    assert concepts("Value at risk") == ["conceptvalueatrisk"]
    assert concepts("variance of pdf files, EBITDA") == ["conceptebitda"]
    names = [n for group in CONCEPTS.values() for n in group]
    assert len(names) == len(set(names))
    assert read("implied \u03c3").split() == ["implied", "sigma"]


@pytest.mark.parametrize(
    ("line", "formula"),
    [
        ("EL = PD * LGD * EAD", True),
        ("$$ x + y $$", True),
        ("C = S * N(d1)", True),
        ("Set mode = fast before you start.", False),
        ("a == b", False),
        ("We assume x >= 3.", False),
    ],
)
def test_only_mathematics_counts_as_a_formula(line: str, formula: bool) -> None:
    assert formula_lines(f"# Title\n{line}") == ([1] if formula else [])


def test_display_mathematics_over_several_lines() -> None:
    assert formula_lines("text\n$$\na = b\n$$\nmore") == [2]


@pytest.mark.parametrize(
    ("one", "two", "same"),
    [
        (("1.2", "billion EUR"), ("1,200", "million EUR"), True),
        (("150", "basis points"), ("1.50", "percent"), True),
        (("1.2", "billion EUR"), ("1.2", "billion USD"), False),
        (("3", "years"), ("36", "months"), False),
        (("0.1", "million EUR"), ("100", "thousand EUR"), True),
    ],
)
def test_units_are_compared_only_by_exact_scale(one: tuple[str, str], two: tuple[str, str], same: bool) -> None:
    assert (common_unit(*one) == common_unit(*two)) is same


def test_an_equal_figure_in_another_unit_is_no_conflict(library: Library) -> None:
    fees = library.brief("By how much did management fees lower the net return a year?", DESK)
    assert fees["conflicts"] == []
    revenue = library.brief("What was Orchid revenue for fiscal 2025?", DESK)
    (conflict,) = revenue["conflicts"]
    assert {p["value"] for p in conflict["positions"]} == {"1.2", "1,200", "1,340"}


def test_a_copy_is_no_second_support(library: Library) -> None:
    brief = library.brief("By how much did management fees lower the net return a year?", DESK)
    copies = {s["citation"]["source_id"]: s.get("same_text_as") for s in brief["source_statements"]}
    assert copies == {"fee-paper": None, "fee-paper-mirror": "fee-paper", "fee-review": None}


def test_a_replaced_source_is_marked_and_makes_no_conflict(library: Library) -> None:
    brief = library.brief("How much capex did Orchid have?", DESK)
    marks = {s["citation"]["source_id"]: s.get("replaced_by") for s in brief["source_statements"]}
    assert marks == {"orchid-filing": None, "orchid-old-model": ["orchid-filing"]}
    assert brief["conflicts"] == []
    assert any("orchid-filing replaces orchid-old-model" in x for x in brief["limitations"])


def test_a_formula_is_quoted_exactly_or_not_at_all(library: Library) -> None:
    brief = library.brief("What is the formula for the weighted average cost of capital?", DESK)
    (statement,) = brief["source_statements"]
    assert statement["formulas"] == [{"line": 7, "text": "$$ WACC = E/V * r_e + D/V * r_d * (1 - t) $$"}]
    assert library.verify(brief, DESK) == 1
    none = library.brief("What is the formula for the Sharpe ratio?", DESK)
    assert none["status"] == "abstained"
    # Two names in one text: whose formula it is stays open, so the text gives none for either.
    text = "# Two measures\n## Words\nVaR and CVaR are compared.\n## Form\nm = a * b\n"
    row = {**finance_cases.library_document()["revisions"][0], "source_id": "two", "text": text, "models": []}
    row["sha256"] = hashlib.sha256(text.encode()).hexdigest()
    two = Library.load({"contract": "gefi.model.research-library.draft", "revisions": [row]})
    assert two.brief("What is the formula for CVaR?", DESK)["status"] == "abstained"


def test_a_question_about_an_amount_needs_an_amount(library: Library) -> None:
    assert library.brief("How high was the probability of default of unsecured loans?", DESK)["status"] == "abstained"


def test_revisions_show_what_changed(library: Library) -> None:
    found = library.history("duration-memo", DESK)
    (step,) = found["changes"]
    assert (step["from"], step["to"], step["sections_added"]) == ("r1", "r2", ["Convexity"])
    assert step["figures_changed"][0]["from"] == "6.1 years"
    assert step["figures_changed"][0]["to"] == "5.8 years"
    then = Scope("desk", "2026-03-01T00:00:00Z", NOW)
    assert library.history("duration-memo", then)["revisions"] == ["r1"]
    old = library.brief("What was the modified duration of the sample?", then)
    assert any("has a newer revision" in x for x in old["limitations"])
    with pytest.raises(ResearchError, match="source_not_available"):
        library.history("nowhere", DESK)


def test_only_what_the_owner_admits_enters_the_library(document: dict[str, Any]) -> None:
    owner = Owner(document)
    owner.rows["var-study", "r1"]["problems"] = ["right_missing:rag"]
    owner.rows["vol-note", "r1"]["read_until"] = None
    owner.rows["npv-note", "r1"]["sha256"] = "0" * 64
    del owner.rows["wacc-guide", "r1"]
    items = [dict(r) for r in document["revisions"]]
    next(i for i in items if i["source_id"] == "option-paper")["workspace"] = None
    links = [Relation("supports", "var-study", "cvar-study")]
    library, refused = Library.admitted(items, owner, relations=links)
    assert {r["source_id"]: r["problems"] for r in refused} == {
        "wacc-guide": ["source_unknown"],
        "var-study": ["right_missing:rag"],
        "vol-note": ["right_to_read_missing"],
        "npv-note": ["source_digest_mismatch"],
        "option-paper": ["workspace_not_named"],
    }
    assert library.relations == ()  # one end is not admitted
    assert library.brief("How high was VaR at the 99 percent level?", DESK)["status"] == "abstained"


@pytest.mark.parametrize(
    "change",
    [
        {"withdrawn_at": "2026-12-01T00:00:00Z"},
        {"read_until": "2026-12-01T00:00:00Z"},
        {"problems": ["claim_revoked"]},
        {"sha256": "0" * 64},
    ],
)
def test_the_owner_is_asked_again_before_anything_is_shown(document: dict[str, Any], change: dict[str, Any]) -> None:
    owner = Owner(document)
    library, refused = Library.admitted(document["revisions"], owner)
    assert refused == []
    question = "How high was CVaR at the 97.5 percent level?"
    brief = library.brief(question, DESK)
    assert "6.4" in render(library, brief, DESK)
    owner.rows["cvar-study", "r1"].update(change)
    with pytest.raises(ResearchError, match="citation_not_current"):
        render(library, brief, DESK)
    again = library.brief(question, DESK)  # the same library object, without a rebuild
    assert again["status"] == "abstained"
    assert "6.4" not in str(again)
    assert any("cvar-study is not used" in x for x in again["limitations"])


def test_an_owner_that_answers_for_another_source_admits_nothing(document: dict[str, Any]) -> None:
    other = {**Owner(document).rows["npv-note", "r1"]}
    _, refused = Library.admitted(document["revisions"][:1], lambda *_: other)
    assert refused[0]["problems"] == ["terms_of_another_source"]
    _, refused = Library.admitted(document["revisions"][:1], lambda *_: {"problems": []})
    assert refused[0]["problems"] == ["terms_malformed"]


def test_models_are_put_beside_the_sources_that_name_them(library: Library) -> None:
    brief = library.brief("What does WACC blend?", DESK)
    row = {"status": "integrated", "missing": ["owner"], "calculations": [
        {"path": "a.py", "symbol": "f", "found": True}, {"path": "b.py", "symbol": "g", "found": False}]}  # fmt: skip
    (link,) = model_links(brief, {"model-dcf": row}.get)
    assert (link["status"], link["calculations"], link["relation"]) == ("integrated", ["a.py#f"], "named_by_source")
    absent = model_links(brief, lambda _: None)[0]
    assert (absent["status"], absent["versions"], absent["input_data"]) == ("not_in_repository", [], None)


def test_a_model_beside_a_source_shows_its_data_limits_and_what_was_tested(library: Library) -> None:
    def version(name: str, experiment: str, declared: str = "verified", problems: Any = ()) -> dict[str, Any]:
        states = {"declared": declared, "experiment": experiment, "qualified": "no_record"}
        return {"version": name, "input": {"type": "object"}, "states": states, "problems": list(problems)}

    row = {
        "status": "integrated", "missing": [], "calculations": [],
        "contracts": [
            version("dcf-1", "none_for_this_version"), version("dcf-2", "passed"), version("dcf-3", "failed"),
            version("dcf-4", "passed", declared="drifted"), version("dcf-5", "passed", problems=["import_missing"]),
        ],
        "data": {"requirement": [{"version": "dcf-2", "stated": "forecast cash flows"}]},
        "limits": [{"version": "dcf-2", "path": "d.json", "pointer": "/limitations/0", "text": "No inflation."}],
    }  # fmt: skip
    (link,) = model_links(library.brief("What does WACC blend?", DESK), {"model-dcf": row}.get)
    assert link["tested_versions"] == ["dcf-2"]
    assert link["qualification"] == "no_record"
    assert "weighted average cost of capital" in link["concepts"]
    assert (link["input_data"], link["limits"]) == (row["data"], row["limits"])
    assert [v["version"] for v in link["versions"]] == ["dcf-1", "dcf-2", "dcf-3", "dcf-4", "dcf-5"]


@pytest.mark.parametrize(("cases", "recall"), [(finance_cases, 950), (frozen_cases, 900)])
def test_development_questions(cases: Any, recall: int) -> None:
    arm = research(cases.library(), cases.QUESTIONS)["arms"]["text"]
    assert arm["false_support"] == []
    assert arm["wrong_line"] == []
    assert arm["all"]["recall_per_mille"] >= recall
    assert arm["all"]["conflicts_invented"] == 0
    assert arm["all"]["conflicts_shown"] == arm["all"]["conflicts_expected"] == 1


def clash(workspace: str = "desk", relations: tuple[Relation, ...] = ()) -> tuple[Library, Owner]:
    """`plain` says that a fee is 412, `secret` says 777. The owner answers for both at every call."""
    row: dict[str, Any] = {
        "revision": "r1", "workspace": workspace, "system": "fixture", "known_at": "2026-01-01T00:00:00Z",
        "fresh_until": "2027-12-31T00:00:00Z", "read_until": "2027-12-31T00:00:00Z",
    }  # fmt: skip
    fees = {"plain": "412", "secret": "777"}
    texts = {name: f"# Fee\n\nThe Quarry custody fee was {fee} USD in 2025.\n" for name, fee in fees.items()}
    items = [
        {**row, "source_id": name, "title": f"Note {name}", "text": text,
         "sha256": hashlib.sha256(text.encode()).hexdigest(),
         "measurements": [{"subject": "Quarry", "metric": "custody fee", "period": "2025", "unit": "USD",
                           "value": fees[name], "line": 3}]}
        for name, text in texts.items()
    ]  # fmt: skip
    owner = Owner({"revisions": items})
    library, refused = Library.admitted(items, owner, relations=relations)
    assert refused == []
    return library, owner


FEE = "What was the Quarry custody fee in 2025?"


@pytest.mark.parametrize("change", [{"problems": ["source_revoked"]}, {"withdrawn_at": NOW}, {"read_until": NOW}])
def test_after_a_withdrawal_no_reader_of_the_library_gives_anything_of_the_source(change: dict[str, Any]) -> None:
    """Every public method of `Library` is called. A new one has to be added here."""
    library, owner = clash(relations=(Relation("contradicts", "secret", "plain"),))
    before = library.brief(FEE, DESK)
    assert "777" in render(library, before, DESK)
    quote = {"text": "It was 777 USD.", "quote": "777 USD", "source_id": "secret", "revision": "r1"}
    stolen = {"text": "It was 777 USD.", "quote": "777 USD", "source_id": "plain", "revision": "r1"}
    assert library.check_draft([quote], DESK) == []
    owner.rows["secret", "r1"].update(change)

    def history() -> Any:
        with pytest.raises(ResearchError, match="source_not_available"):
            library.history("secret", DESK)

    def verify() -> Any:
        with pytest.raises(ResearchError, match="citation_not_current"):
            library.verify(before, DESK)
        with pytest.raises(ResearchError, match="citation_not_current"):
            render(library, before, DESK)

    readers: dict[str, Any] = {
        "visible": lambda: sorted(library.visible(DESK).revisions),
        "history": history,
        "verify": verify,
        "search": lambda: [h.section.text for h in library.search(FEE, DESK)],
        "brief": lambda: render(library, library.brief(FEE, DESK), DESK),
        # The quote is in no source that may be read, so the check must not say that another one has it.
        "check_draft": lambda: [p["problem"] for p in library.check_draft([quote, stolen], DESK)],
    }
    made = {"load", "admitted"}  # They take documents and return a library.
    assert set(readers) == {n for n in vars(Library) if not n.startswith("_")} - made
    told = {name: read() for name, read in readers.items()}
    assert "777" not in str(told)
    assert told["visible"] == ["plain"]
    assert told["check_draft"] == ["source_not_available", "quote_not_in_source"]
    after = library.brief(FEE, DESK)
    assert after["conflicts"] == []
    assert any(x.startswith("secret is not used, because its owner no longer allows it") for x in after["limitations"])


def test_a_withdrawn_source_replaces_nothing_and_an_old_conflict_does_not_pass() -> None:
    library, owner = clash(relations=(Relation("supersedes", "secret", "plain"),))
    before = library.brief(FEE, DESK)
    assert (before["conflicts"], "replaces plain" in " ".join(before["limitations"])) == ([], True)
    owner.rows["secret", "r1"]["problems"] = ["source_revoked"]
    after = library.brief(FEE, DESK)
    assert "replaces plain" not in " ".join(after["limitations"])
    assert all("replaced_by" not in s for s in after["source_statements"])
    # A third source that differs is an open conflict again, now that nothing valid replaces `plain`.
    library, owner = clash()
    first = library.brief(FEE, DESK, limit=1)
    assert len(first["source_statements"]) == 1
    other = next(p["source_id"] for p in first["conflicts"][0]["positions"]
                 if p["source_id"] != first["source_statements"][0]["citation"]["source_id"])  # fmt: skip
    owner.rows[other, "r1"]["problems"] = ["source_revoked"]
    with pytest.raises(ResearchError, match="citation_not_current"):
        library.verify(first, DESK)
