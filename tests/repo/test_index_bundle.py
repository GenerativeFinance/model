"""Wire controls for the pinned product index. All examples are constructed for these tests."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from gefi_model.adapters.repo.upstream.bridge import INDEX_SCHEMAS, BridgeError, check_index_bundle
from gefi_model.canonical import canonical_bytes

COMMIT = "a" * 40
TREE = "b" * 40


def _seal(doc: dict[str, Any]) -> dict[str, Any]:
    return {**doc, "digest": hashlib.sha256(canonical_bytes(doc) + b"\n").hexdigest()}


def _bundle() -> dict[str, Any]:
    documents = {
        name: _seal({"schema": schema, "commit": COMMIT, "tree": TREE})
        for name, schema in INDEX_SCHEMAS.items()
        if name != "routes"
    }
    documents["routes"] = _seal(
        {"schema": INDEX_SCHEMAS["routes"], "commit": COMMIT, "graph": documents["graph"]["digest"]}
    )
    return documents


def test_the_pinned_index_bundle_is_accepted() -> None:
    check_index_bundle(_bundle(), COMMIT, TREE)


@pytest.mark.parametrize(
    ("name", "field", "value", "code"),
    [
        ("index", "schema", "gefi.repo-index/v2", "upstream_index_schema_unknown"),
        ("migrations", "tree", "c" * 40, "upstream_index_revision_mismatch"),
        ("graph", "commit", "d" * 40, "upstream_index_revision_mismatch"),
        ("index", "files", [], "upstream_index_digest_mismatch"),
        ("routes", "graph", "e" * 64, "upstream_index_revision_mismatch"),
    ],
)
def test_incompatible_index_bundle_is_refused(name: str, field: str, value: Any, code: str) -> None:
    documents = _bundle()
    documents[name][field] = value
    if name == "routes":
        documents[name].pop("digest")
        documents[name] = _seal(documents[name])
    with pytest.raises(BridgeError, match=code):
        check_index_bundle(documents, COMMIT, TREE)
