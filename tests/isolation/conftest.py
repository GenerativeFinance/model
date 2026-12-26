"""The shared-kernel prototype and its image, built once for all tests that start a real guest."""

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from isolation import image

from gefi_model.policy.common import Denied
from gefi_model.runner.namespaces import NamespaceBackend


@pytest.fixture(scope="session")
def root() -> Iterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix="gefi-image-", dir="/tmp"))
    folder.chmod(0o755)
    try:
        yield image.build(folder)
    finally:
        shutil.rmtree(folder)


@pytest.fixture(scope="session")
def backend(root: Path) -> NamespaceBackend:
    made = NamespaceBackend(root, image.python())
    try:
        made.prove()
    except Denied as error:
        if made.setup_failure:
            raise
        pytest.skip(f"{error.code}: this host cannot run the shared-kernel prototype")
    return made


@pytest.fixture
def folder() -> Iterator[Path]:
    made = Path(tempfile.mkdtemp(prefix="gefi-test-", dir="/tmp"))
    made.chmod(0o711)
    yield made
    shutil.rmtree(made)


@pytest.fixture(scope="session")
def node_backend(backend: NamespaceBackend) -> Iterator[NamespaceBackend]:
    """The same prototype, whose proofs were made with the Python image, on an image that holds only Node."""
    program = image.node()
    if program is None:
        pytest.skip("there is no Node program on this host")
    folder = Path(tempfile.mkdtemp(prefix="gefi-image-node-", dir="/tmp"))
    folder.chmod(0o755)
    try:
        yield NamespaceBackend(image.build_node(folder, program), image.python())
    finally:
        shutil.rmtree(folder)
