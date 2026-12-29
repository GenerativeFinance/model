"""`docs/upstream.md` is made from the lock. A sentence written into it by hand would be lost with the next run."""

from __future__ import annotations

import re
from pathlib import Path

from gefi_model.cli import main

ROOT = Path(__file__).parents[2]
COMMITTED = ROOT / "docs/upstream.md"


def test_the_committed_page_is_the_generated_one(tmp_path: Path) -> None:
    made = tmp_path / "upstream.md"
    assert main(["upstream", "docs", "--lock", str(ROOT / "contracts/gefi-lock.json"), "--docs", str(made)]) == 0
    hint = "change upstream/report.py or the lock, then run `gefi-model upstream docs`"
    assert COMMITTED.read_bytes() == made.read_bytes(), hint


def test_its_links_to_files_of_this_repository_lead_somewhere() -> None:
    links = [t for t in re.findall(r"\]\(([^)\s]+)\)", COMMITTED.read_text()) if not t.startswith(("http", "#"))]
    assert links
    assert [t for t in links if not (COMMITTED.parent / t.partition("#")[0]).is_file()] == []
