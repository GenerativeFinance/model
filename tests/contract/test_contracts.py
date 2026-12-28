import json
from pathlib import Path

import factories
import pytest
from jsonschema import Draft202012Validator

from gefi_model.cli import render_schema
from gefi_model.contracts import CORE_CONTRACTS, ContractRegistry, schema_filename
from gefi_model.errors import ContractError

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "contracts"
VALID = sorted((FIXTURES / "valid").glob("*.json"))
INVALID = sorted((FIXTURES / "invalid").glob("*.json"))
GOLDEN = json.loads((FIXTURES / "golden-digests.json").read_text())
REGISTRY = ContractRegistry()

# Rules that compare fields. The JSON schema cannot express them, so only the parser refuses these documents.
BEYOND_SCHEMA = {"inconsistent_contract", "self_review", "invalid_timestamp"}


def test_every_core_contract_has_a_golden_document() -> None:
    assert {p.name for p in VALID} == set(GOLDEN)
    assert {REGISTRY.parse(p.read_bytes()).CONTRACT for p in VALID} == {c.CONTRACT for c in CORE_CONTRACTS}


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_golden_document_round_trips_to_a_frozen_digest(path: Path) -> None:
    first = REGISTRY.parse(path.read_bytes())
    second = REGISTRY.parse(first.canonical())
    assert first == second
    assert first.canonical() == second.canonical()
    assert first.digest() == GOLDEN[path.name], "v1 is frozen; add a v2 contract instead"


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_golden_document_matches_the_published_schema(path: Path) -> None:
    value = json.loads(path.read_text())
    schema = json.loads((ROOT / "schemas" / schema_filename(value["contract"])).read_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(value)


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_document_is_refused_with_its_stable_code(path: Path) -> None:
    """The expected code is part of the file name: <case>.<code>.json."""
    with pytest.raises(ContractError) as refused:
        REGISTRY.parse(path.read_bytes())
    assert refused.value.code == path.stem.rsplit(".", 1)[1]


# An unknown contract has no schema, so there is nothing that could be asked about those cases.
WITH_SCHEMA = [path for path in INVALID if not path.stem.endswith(".unknown_schema")]


@pytest.mark.parametrize("path", WITH_SCHEMA, ids=lambda p: p.stem)
def test_schema_refuses_everything_it_can_express(path: Path) -> None:
    value = json.loads(path.read_text())
    code = path.stem.rsplit(".", 1)[1]
    schema = REGISTRY.json_schema(value["contract"])
    assert Draft202012Validator(schema).is_valid(value) == (code in BEYOND_SCHEMA)


def test_published_schemas_are_current() -> None:
    for name in REGISTRY.names():
        assert (ROOT / "schemas" / schema_filename(name)).read_text() == render_schema(REGISTRY, name)


def test_factories_match_the_golden_documents() -> None:
    assert {f"{name}.v1.json": build().digest() for name, build in factories.ALL.items()} == GOLDEN
