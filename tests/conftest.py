from collections.abc import Iterator
from pathlib import Path

import pytest
from harness import Harness


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    made = Harness(tmp_path / "state" / "controller.sqlite3")
    yield made
    made.journal.close()
