"""Lists what runs have on this host right now, and who owns it. It ends nothing and deletes nothing.

    python -m gefi_model.runner.residue [--state FOLDER --scratch FOLDER]

`abandoned` means that the owner is certainly gone. `in_use` belongs to a living process. For `unclear` nobody can say,
and then a person decides. Without `--state`, the group of a run is `unclear`, because only the journal names its owner.
An adopted run stays `unclear` until a supervisor starts.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from gefi_model.canonical import strict_loads
from gefi_model.errors import ContractError
from gefi_model.runner.namespaces import CGROUPS, CONTROLLERS, PROOF_FOLDER, PROOF_RUN, proof_owner
from gefi_model.runner.owner import Owner, State

Verdict = Literal["in_use", "abandoned", "unclear"]
_RUN = "gefi-run-"
_VERDICTS: dict[State, Verdict] = {"own": "in_use", "alive": "in_use", "gone": "abandoned", "unknown": "unclear"}


@dataclass(frozen=True, order=True)
class Residue:
    kind: Literal["group", "folder", "run"]
    name: str
    verdict: Verdict
    processes: int = 0


def verdict(owner: Owner | None) -> Verdict:
    return "unclear" if owner is None else _VERDICTS[owner.state()]


def owners(state: Path) -> dict[str, Verdict]:
    """The runs of a journal that have no receipt. It is read without its lock, so its supervisor may be running."""
    found: dict[str, Verdict] = {}
    conn = sqlite3.connect(f"{(state / 'runs.sqlite3').absolute().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        rows = conn.execute(
            "SELECT run_id, (SELECT body FROM chain WHERE chain.run_id = runs.run_id ORDER BY seq DESC LIMIT 1)"
            " FROM runs WHERE receipt IS NULL"
        ).fetchall()
    finally:
        conn.close()
    for run_id, raw in rows:
        try:
            body = strict_loads(raw or b"")
        except ContractError:
            body = None
        found[run_id] = verdict(Owner.parse(body.get("owner") if isinstance(body, dict) else None))
    return found


def report(state: Path | None = None, scratch: Path | None = None) -> list[Residue]:
    runs = {} if state is None else owners(state)
    return sorted({*_groups(runs), *_folders(runs, scratch), *(Residue("run", name, runs[name]) for name in runs)})


def _groups(runs: dict[str, Verdict]) -> Iterator[Residue]:
    for name in {path.name for kind in CONTROLLERS for path in (CGROUPS / kind).glob(f"{_RUN}*")}:
        run_id = name.removeprefix(_RUN)
        proof = run_id.startswith(PROOF_RUN)
        found = verdict(proof_owner(run_id.removeprefix(PROOF_RUN))) if proof else runs.get(run_id, "unclear")
        members: set[str] = set()
        for kind in CONTROLLERS:
            try:
                members.update((CGROUPS / kind / name / "cgroup.procs").read_text().split())
            except OSError:  # it ended while this looked
                continue
        yield Residue("group", name, found, len(members))


def _folders(runs: dict[str, Verdict], scratch: Path | None) -> Iterator[Residue]:
    for folder in Path("/tmp").glob(f"{PROOF_FOLDER}*"):  # noqa: S108 - it only lists
        yield Residue("folder", folder.name, verdict(proof_owner(folder.name.removeprefix(PROOF_FOLDER))))
    for folder in () if scratch is None else scratch.glob(f"{_RUN}*"):
        yield Residue("folder", folder.name, runs.get(folder.name.removeprefix(_RUN), "unclear"))


def main(argv: Sequence[str] | None = None) -> int:
    """Exit code 1 if something is abandoned or unclear."""
    parser = argparse.ArgumentParser(description="List what runs have on this host. Nothing is ended or deleted.")
    parser.add_argument("--state", type=Path, help="the folder of a run journal")
    parser.add_argument("--scratch", type=Path, help="the folder where its supervisor puts the files of a run")
    args = parser.parse_args(argv)
    found = report(args.state, args.scratch)
    json.dump([asdict(item) for item in found], sys.stdout, indent=2)
    sys.stdout.write("\n")
    return int(any(item.verdict != "in_use" for item in found))


if __name__ == "__main__":
    raise SystemExit(main())
