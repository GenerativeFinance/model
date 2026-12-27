import subprocess
import tomllib
from pathlib import Path

from gefi_model.paths import covers, normalize_path

ROOT = Path(__file__).resolve().parents[2]
DATA = tomllib.loads((ROOT / "ownership.toml").read_text())
OWNERS = {path: name for name, entry in DATA["sessions"].items() for path in entry["paths"]}


def test_six_sessions_with_distinct_valid_paths() -> None:
    assert sorted(entry["number"] for entry in DATA["sessions"].values()) == [1, 2, 3, 4, 5, 6]
    paths = [p for entry in [*DATA["sessions"].values(), DATA["unassigned"]] for p in entry["paths"]]
    assert len({p.casefold() for p in paths}) == len(paths)
    assert [normalize_path(p) for p in paths] == paths


def test_each_child_issue_is_listed_once() -> None:
    issues = [i for entry in [*DATA["sessions"].values(), DATA["unassigned"]] for i in entry["issues"]]
    # 1 and 34 are epics. The connector's issues, 48 to 85, are divided by epic 48.
    assert sorted(issues) == [*range(2, 27), *range(35, 48)]


def test_every_tracked_file_has_an_owner() -> None:
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, text=True)
    files = [f for f in listing.stdout.split("\0") if f]
    connectors = [path for entry in DATA["connectors"].values() for path in entry["paths"]]
    claimed = [*OWNERS, *connectors, *DATA["unassigned"]["paths"]]
    assert [f for f in files if not any(covers(p, f) for p in claimed)] == []
