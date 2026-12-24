"""Inputs an attacker could place in an issue, a plan or a model proposal."""

import json

import factories
import pytest
from jsonschema import Draft202012Validator

from gefi_model.contracts import Capability, ContractRegistry
from gefi_model.errors import ContractError

REGISTRY = ContractRegistry()
ESCAPES = [
    "", "/", "/etc/passwd", "..", "../x", "a/../b", "a/..", "./a", "a/.", "a//b", "a/", "~/x", "~root", "C:/x", "C:x",
    "a\\..\\b", ".git", ".git/config", "a/.GIT/hooks", "a\x00b", "a\nb", "a\n", "a\x7f", "a\u202eb", "a/*", "a?b",
    "caf\u0065\u0301", "x" * 513,
]  # fmt: skip


@pytest.mark.parametrize("path", ESCAPES, ids=ascii)
def test_path_escape_is_refused_by_the_parser(path: str) -> None:
    value = factories.task().to_wire() | {"allowed_paths": [path]}
    with pytest.raises(ContractError):
        REGISTRY.parse(json.dumps(value))


@pytest.mark.parametrize("path", ["/etc/passwd", "../x", "a/../b", "a/..", "a//b", "a\n", ".git/config", "a\\b", "a/"])
def test_published_schema_also_refuses_common_escapes(path: str) -> None:
    value = factories.task().to_wire() | {"allowed_paths": [path]}
    assert not Draft202012Validator(REGISTRY.json_schema("gefi.model.task.v1")).is_valid(value)


@pytest.mark.parametrize("sha", ["a" * 40 + "\n", "A" * 40, "a" * 39, "refs/heads/main", "\uff41" * 40])
def test_only_a_full_lower_case_commit_is_accepted(sha: str) -> None:
    with pytest.raises(ContractError) as refused:
        REGISTRY.parse(json.dumps(factories.task().to_wire() | {"base_sha": sha}))
    assert refused.value.code == "invalid_sha"


def test_no_capability_can_express_a_remote_or_privileged_action() -> None:
    words = {"push", "merge", "deploy", "network", "secret", "publish", "approve", "shell", "admin"}
    assert not {c for c in Capability if words & set(c.value.split("_"))}


def test_documents_are_immutable() -> None:
    task = factories.task()
    with pytest.raises(ValueError, match="frozen"):
        task.base_sha = "b" * 40  # type: ignore[misc]


def test_error_does_not_echo_the_rejected_value() -> None:
    value = factories.task().to_wire() | {"base_sha": "token-SECRET"}
    with pytest.raises(ContractError) as refused:
        REGISTRY.parse(json.dumps(value))
    assert "SECRET" not in json.dumps(refused.value.to_json())
