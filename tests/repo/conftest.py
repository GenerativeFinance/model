"""The synthetic product, indexed once by the test double and once by the real pinned package when it is available."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from repo.product import PRODUCT
from repo.support import GEFI, ROOT, Repo
from repo.upstream_double import DoubleBridge

from gefi_model.adapters.repo.git import Git
from gefi_model.adapters.repo.query import Index
from gefi_model.adapters.repo.store import Store
from gefi_model.adapters.repo.upstream.bridge import Bridge


@dataclass
class World:
    repo: Repo
    git: Git
    store: Store
    bridge: Any
    commit: str

    def build(self, commit: str | None = None, **options: Any) -> Index:
        self.commit = commit or self.commit
        self.store.build(self.git, self.bridge, self.commit, use_members=False, **options)
        return self.open(self.commit)

    def open(self, commit: str | None = None) -> Index:
        return Index(self.git, self.store.open(commit)[0])


def make_world(folder: Path, engine: str) -> World:
    if engine == "real" and not GEFI:
        pytest.skip("GEFI_MODEL_PRODUCT_REPO is not set")
    repo = Repo(folder / "product")
    commit = repo.commit("start", PRODUCT)
    bridge: Any = DoubleBridge()
    if engine == "real":
        bridge = Bridge(GEFI, json.loads((ROOT / "contracts/gefi-lock.json").read_bytes()), folder / "cache")
    return World(repo, Git(repo.path), Store(folder / "index"), bridge, commit)


@pytest.fixture(params=["double", "real"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> World:
    return make_world(tmp_path, request.param)


@pytest.fixture(scope="session", params=["double", "real"])
def product(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Index]:
    """Read-only: the product at its first commit."""
    index = make_world(tmp_path_factory.mktemp("product"), request.param).build()
    yield index
    index.db.close()
