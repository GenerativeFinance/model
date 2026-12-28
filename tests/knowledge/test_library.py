"""Specialist cards and assemblies (issue #35). The product in these tests is invented."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from knowledge_support import (
    DECISION,
    FAR,
    FakeClock,
    H,
    admit,
    claim,
    evidence,
    granted,
    refuses,
    right,
    source,
    store,
)

from gefi_model.canonical import sha256_hex
from gefi_model.config import Settings
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.assembly import SpecialistAssembly, assemble, problems, profile_of
from gefi_model.knowledge.catalogue import COLUMNS, Checks, DatasetNeed, EvaluationNeed, compile_catalogue, eligibility
from gefi_model.knowledge.cli import COMMANDS, git_reader, read_registers
from gefi_model.knowledge.library import CATALOGUE, SECTIONS, Library, SpecialistCard, read_product, receipt, render

COMMIT = "c" * 40
DECLARED = "platform/services/quant-engine/declarations/"


class Product:
    """An invented product repository with the map that session C's command would print for it."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.models: list[dict[str, Any]] = []
        self.domain: list[dict[str, Any]] = []

    def put(self, path: str, value: Any) -> dict[str, Any]:
        self.files[path] = value.encode() if isinstance(value, str) else json.dumps(value).encode()
        return {"path": path, "check": "same"}

    def add(self, name: str, *versions: dict[str, Any], **over: Any) -> dict[str, Any]:
        number = f"GF-T{len(self.models) + 1}"
        shape = {"sha256": H("shape"), "fields": ["amount"], "required": ["amount"], "alternatives": 0}
        listed = []
        for index, change in enumerate(versions):
            version = str(change.get("version", f"{name}-1.{index}.0"))
            body = {
                "permittedUse": ["Synthetic ratios."],
                "limitations": ["Invented for a test."],
                "units": {"money": "EUR cents"},
                "dataRequirement": "none",
                **change.get("body", {}),
            }
            listed.append(
                {
                    "version": version,
                    "declaration": self.put(f"{DECLARED}{name}-{index}.json", body),
                    "entry": f"syn.{name}.run",
                    "module": self.put(f"engine/{name}.py", f"# {name} {change.get('code', 1)}\n"),
                    "dependencies": [self.put("engine/shared.py", "# shared\n")],
                    "capability": "deterministic",
                    "input": shape,
                    "output": shape,
                    "owner": "Quant Team",
                    **change.get("row", {}),
                }
            )
        item = {
            "id": f"model-{name}",
            "experiment_id": number,
            "slug": name,
            "name": name.title(),
            "family": "Risk / Tests",
            "page": None,
            "versions": listed,
            "routed_versions": [],
            "evaluation": {"state": "no_admitted_evidence", "experiment": None, "disagreements": 0},
            **over,
        }
        self.models.append(item)
        self.domain.append(
            {
                "id": item["id"],
                "name": item["name"],
                "family": item["family"],
                "experimentId": number,
                "availability": "planned",
                "permittedUse": ["research only"],
                "evaluationRequirements": ["Run the experiment"],
            }
        )
        return item

    def map(self) -> dict[str, Any]:
        self.put(CATALOGUE, self.domain)
        self.put("list.json", [m["id"] for m in self.models])
        return {
            "repository": "GenerativeFinance/gefi",
            "commit": COMMIT,
            "sources": [{"path": "list.json", "sha256": sha256_hex(self.files["list.json"])}],
            "models": self.models,
            "reconciliation": {"originals": {"found": len(self.models)}},
        }

    def library(self) -> Library:
        return read_product(self.map(), self.files.get)


@pytest.fixture
def product() -> Product:
    made = Product()
    made.add("ratio", {})
    made.add("planned")
    return made


def test_a_card_says_what_nobody_has_stated(product: Product) -> None:
    cards = product.library().cards
    ready, planned = cards["model-ratio"], cards["model-planned"]
    assert set(ready.sections) == set(SECTIONS)
    assert (ready.sections["scope"], ready.sections["datasets"], ready.sections["engines"]) == ("stated",) * 3
    assert (ready.sections["concepts"], ready.sections["rights"]) == ("not_stated", "not_decided")
    assert planned.engines == ()
    silent = {name for name, state in planned.sections.items() if state == "not_stated"}
    assert silent >= {"scope", "inputs", "outputs", "engines", "limitations"}
    assert ready.engines[0].definitions[0].about == "units.money"
    assert not ready.qualified
    with pytest.raises(ValueError, match="qualified"):
        SpecialistCard.model_validate({**ready.model_dump(), "qualified": True})


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"row": {"module": {"path": "engine/ratio.py", "check": "differs"}}}, "engine_file_differs"),
        ({"row": {"module": {"path": "engine/ratio.py", "check": "no_digest_stated"}}}, "engine_digest_not_stated"),
        ({"row": {"dependencies": [{"path": "engine/gone.py", "check": "missing"}]}}, "engine_file_missing"),
    ],
)
def test_an_engine_whose_files_do_not_fit_is_named(change: dict[str, Any], problem: str) -> None:
    made = Product()
    made.add("ratio", change)
    assert problem in made.library().cards["model-ratio"].problems


def test_records_that_disagree_are_named(product: Product) -> None:
    product.domain[0]["name"] = "Another"
    product.domain.pop()
    cards = product.library().cards
    assert cards["model-ratio"].sections["identity"] == "contradicted"
    assert cards["model-planned"].problems == ("definition_not_in_domain_catalogue",)


def test_two_declarations_of_one_version_name_no_engine() -> None:
    made = Product()
    made.add("twice", {"version": "v1"}, {"version": "v1"})
    card = made.library().cards["model-twice"]
    assert (len(card.engines), card.engine("v1"), card.sections["engines"]) == (2, None, "contradicted")


def test_a_part_of_the_product_or_another_commit_is_refused(product: Product) -> None:
    whole = product.map()
    refuses("product_map_not_whole", read_product, {**whole, "models": whole["models"][:1]}, product.files.get)
    refuses("product_map_malformed", read_product, {**whole, "models": []}, product.files.get)
    product.files["list.json"] = b"[]"
    refuses("product_map_of_other_commit", read_product, whole, product.files.get)


def test_a_bad_definition_is_set_aside_and_counted(product: Product) -> None:
    product.add("broken", {"body": {"limitations": ["x" * 5_000]}})
    library = product.library()
    assert library.refused == (("model-broken", "definition_unreadable"),)
    made = receipt(library, compile_catalogue([library.export]))
    assert made["refused"] == {"definition_unreadable": 1}
    # One is missing, so the list no longer counts as whole.
    assert made["reconciliation"]["kinds"]["original"]["state"] == "unavailable"


def test_the_product_does_not_speak_for_proposals(product: Product) -> None:
    library = product.library()
    kinds = receipt(library, compile_catalogue([library.export]))["reconciliation"]["kinds"]
    assert kinds["original"] == {"claimed": 92, "found": 2, "difference": -90, "state": "drift"}
    for kind in ("proposal", "extension"):
        assert (kinds[kind]["found"], kinds[kind]["state"]) == (None, "unavailable")


def test_a_run_can_be_repeated_and_names_what_changed(product: Product) -> None:
    def run(previous: Any = None) -> dict[str, Any]:
        library = product.library()
        return receipt(library, compile_catalogue([library.export]), previous)

    first = run()
    assert run() == first
    assert run(first)["since"] == {"added": 0, "removed": 0, "changed": 0}
    product.models.reverse()
    assert run()["library_sha256"] == first["library_sha256"]
    product.models[0]["family"] = product.domain[1]["family"] = "Other"
    product.add("third")
    assert run(first)["since"] == {"added": 1, "removed": 0, "changed": 1}
    assert "model-ratio" not in json.dumps(run())
    refuses("previous_receipt_malformed", run, {})


def test_a_changed_file_names_everything_that_uses_it() -> None:
    made = Product()
    made.add("first", {}, {})
    made.add("second", {})
    library = made.library()
    assert library.users_of("engine/shared.py") == {
        "model-first": ("first-1.0.0", "first-1.1.0"),
        "model-second": ("second-1.0.0",),
    }
    assert set(library.users_of("engine/second.py")) == {"model-second"}
    assert library.resolve("GF-T2") == library.resolve("second") == "model-second"
    assert library.resolve("GF-T9") is None


# Assemblies

NEED = DatasetNeed(contract="syn.balance.v1", use="computation", point_in_time=True)
TESTED = EvaluationNeed(
    requirement="numeric", oracle="hand_worked_cases", receipt_digest=H("receipt"), evaluator="outsider",
    integration=Integration.INTEGRATED, expires_at=FAR, verdict="passed",
    binding_digest=H("binding"), profile_digests=(H("runtime profile"),),
)  # fmt: skip


class Desk:
    def __init__(self) -> None:
        self.product, self.clock = Product(), FakeClock()
        self.product.add("ratio", {})
        self.research = store(clock=self.clock)
        granted(self.research)
        admit(self.research, claim("known", kind="accepted_decision", proof=DECISION), verify=True)
        admit(self.research, claim("proposed"))

    def assemble(self, **over: Any) -> SpecialistAssembly:
        fields: dict[str, Any] = {
            "model": "GF-T1", "engine_version": "ratio-1.0.0", "concepts": ("ratio",),
            "knowledge": (("ratio", "known"),), "datasets": (NEED,), "evaluations": (TESTED,), "tools": ("reader",),
            "author": "writer", "owner": "model-owner", "integration": Integration.INTEGRATED, **over,
        }  # fmt: skip
        return assemble(self.product.library(), self.research, **fields)

    def problems(self, item: SpecialistAssembly) -> list[str]:
        return problems(item, self.product.library(), self.research)


@pytest.fixture
def desk() -> Desk:
    return Desk()


def test_an_assembly_of_admitted_parts_gives_a_profile_to_judge(desk: Desk) -> None:
    made = desk.assemble()
    assert desk.problems(made) == []
    library = desk.product.library()
    whole = compile_catalogue([library.export])
    profile = profile_of(made, library, whole)
    engine = library.cards["model-ratio"].engines[0]
    assert profile.engine is not None
    clean = Checks(lambda *_: [], lambda *_: [], frozenset({"reader"}), frozenset({engine.digest()}))
    result = eligibility(profile, whole, clean, now=desk.research.now)
    assert (result.state, result.problems) == ("eligible_for_supervised_use", ())
    assert eligibility(profile, whole, Checks(), now=desk.research.now).state == "disabled"


def test_a_proposal_does_not_explain_a_model(desk: Desk) -> None:
    assert desk.problems(desk.assemble(knowledge=(("ratio", "proposed"),))) == ["concept_rests_on_a_proposal"]
    both = desk.assemble(knowledge=(("ratio", "proposed"), ("ratio", "known")))
    assert desk.problems(both) == []


def test_what_is_missing_is_named(desk: Desk) -> None:
    assert desk.problems(desk.assemble(concepts=(), knowledge=())) == ["concepts_not_listed"]
    assert desk.problems(desk.assemble(concepts=("ratio", "duration"))) == ["concept_without_knowledge"]
    desk.product = Product()
    quiet: dict[str, Any] = {"permittedUse": [], "limitations": [], "dataRequirement": None}
    desk.product.add("ratio", {"body": quiet, "row": {"input": None, "owner": None}})
    made = desk.assemble(datasets=())
    assert desk.problems(made) == [
        "scope_not_stated", "inputs_not_stated", "limitations_not_stated", "datasets_not_stated",
    ]  # fmt: skip
    library = desk.product.library()
    refuses("engine_terms_not_stated", profile_of, made, library, compile_catalogue([library.export]))


def test_a_withdrawn_source_reaches_the_assembly(desk: Desk) -> None:
    made = desk.assemble()
    result = desk.research.revoke("source:doc-a", actor="rights-officer", reason="withdrawn")
    assert f"model:{made.digest()}" in result["invalidated"]
    assert desk.problems(made) == ["knowledge_claim_revoked", "assembly_derivative_revoked"]


def test_a_changed_engine_or_definition_ends_an_assembly(desk: Desk) -> None:
    made = desk.assemble()
    desk.product = Product()
    desk.product.add("ratio", {"code": 2})
    assert desk.problems(made) == ["engine_or_its_terms_changed"]
    desk.product.models[0]["name"] = desk.product.domain[0]["name"] = "Renamed"
    assert "definition_changed" in desk.problems(made)
    desk.product = Product()
    desk.product.add("ratio")
    assert desk.problems(made) == ["engine_version_unknown"]


def test_only_usable_claims_and_declared_engines_can_be_used(desk: Desk) -> None:
    desk.research.submit(claim("waiting"))
    refuses("claim_candidate", desk.assemble, knowledge=(("ratio", "waiting"),))
    refuses("claim_unknown", desk.assemble, knowledge=(("ratio", "none"),))
    refuses("model_unknown", desk.assemble, model="GF-T9")
    refuses("engine_version_unknown", desk.assemble, engine_version="v9")
    with pytest.raises(ValueError, match="listed concept"):
        desk.assemble(concepts=("other",))


def test_an_expired_right_stops_an_assembly_at_that_moment(desk: Desk) -> None:
    desk.research.register_source(source("doc-b"))
    for kind in ("storage", "index", "rag"):
        desk.research.decide_right(right(kind, "doc-b", expires_at="2026-02-01T00:00:00Z"))
    held = claim("short", kind="accepted_decision", proof=DECISION, evidence=(evidence("doc-b"),))
    admit(desk.research, held, verify=True)
    made = desk.assemble(knowledge=(("ratio", "short"),))
    assert desk.problems(made) == []
    desk.clock.now = "2026-02-01T00:00:00Z"
    assert desk.problems(made)[0] == "knowledge_right_expired_storage"


# The command


def commit(made: Product, repo: Path) -> str:
    """Write the invented product into a repository of its own, and give the commit."""
    for path, body in made.files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(body)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *command], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def test_the_command_writes_private_cards_and_prints_counts(tmp_path: Path, capsys: Any) -> None:
    made, repo, state = Product(), tmp_path / "repo", tmp_path / "state"
    made.add("ratio", {})
    document = made.map()
    at = commit(made, repo)
    (tmp_path / "map.json").write_text(json.dumps({**document, "commit": at}))
    rows = [
        ",".join(COLUMNS),
        "SYN-P1,proposal,,v1,risk,Synthetic,active",
        "SYN-X1,extension,model-ratio,v1,risk,X,active",
    ]
    (tmp_path / "register.csv").write_text("\n".join(rows))
    listed = {"file": "register.csv", "source_id": "register", "revision": "r1", "authority": "research_register",
              "complete": True, "covers": ["proposal", "extension"]}  # fmt: skip
    (tmp_path / "registers.json").write_text(json.dumps([listed]))
    command_ = COMMANDS[0]

    parser = argparse.ArgumentParser()
    command_.configure(parser)
    args = ["--map", str(tmp_path / "map.json"), "--repo", str(repo), "--registers", str(tmp_path / "registers.json")]
    assert command_.run(parser.parse_args(args), Settings(state_dir=state)) == 0
    shown = capsys.readouterr().out
    assert "ratio" not in shown.casefold()
    assert "SYN-" not in shown
    kinds = json.loads(shown)["reconciliation"]["kinds"]
    assert {k: v["found"] for k, v in kinds.items()} == {"original": 1, "proposal": 1, "extension": 1}
    assert (state / "library" / "cards.json").stat().st_mode & 0o777 == 0o600
    (page,) = (state / "library" / "cards").iterdir()
    assert page.stat().st_mode & 0o777 == 0o600
    refuses("path_invalid", git_reader(repo, at), "--help")
    refuses("product_clone_missing", git_reader, repo, "HEAD")
    refuses("state_inside_git_worktree", command_.run, parser.parse_args(args), Settings(state_dir=repo / "s"))
    (tmp_path / "registers.json").write_text(json.dumps([{**listed, "file": "../x"}]))
    refuses("register_list_malformed", read_registers, tmp_path / "registers.json")
    (tmp_path / "registers.json").write_text(json.dumps([{**listed, "covers": ["proposal"]}]))
    refuses("kind_not_covered", read_registers, tmp_path / "registers.json")


def test_a_readable_card_says_first_what_is_open(product: Product) -> None:
    card = next(iter(product.library().cards.values()))
    named = card.model_copy(update={"name": "A <b>name</b>\n# heading"})
    text = render(named)
    assert text.startswith("# A \\<b\\>name\\</b\\> \\# heading\n")
    assert text.index("not a qualified financial model") < text.index("Not settled") < text.index("## Engine")
    assert "- rights: not decided" in text
    assert "- concepts: not stated" in text
    assert render(card) == render(card)
