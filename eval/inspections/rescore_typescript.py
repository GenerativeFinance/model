"""Rescore session 1's TypeScript rules with a scorer that shares no code with theirs.

Usage: python eval/inspections/rescore_typescript.py CHECKOUT

CHECKOUT must hold `cases/ts`. Rules come from the commits that the report names, and cases from the checkout.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

RUNS = (
    ("fdc7572", "cases/ts", (14, 14, 0)),
    ("fdc7572", "cases/ts/second-author", (26, 8, 20)),
    ("83d3260", "cases/ts/second-author", (26, 16, 11)),
    ("83d3260", "cases/ts/third-author", (13, 2, 7)),
)
PROBE = """
import json, sys
from pathlib import Path
from gefi_model.profiles.typescript.rules import Context, run_rules
from gefi_model.profiles.typescript.source import SourceFile

line = lambda text, at: text[:at].count("\\n") + 1
seeded = found = alarms = 0
for manifest in sorted(Path(sys.argv[1]).glob("*/case.json")):
    case = json.loads(manifest.read_text())
    for folder in (manifest.parent / "seeded", manifest.parent / "clean"):
        if not folder.is_dir():
            continue
        paths = [p for p in sorted(folder.iterdir()) if p.suffix in (".ts", ".tsx")]
        files = tuple(SourceFile(p.name, p.read_text()) for p in paths)
        wanted = None
        if folder.name == "seeded":
            text = (folder / case["path"]).read_text()
            assert text.count(case["anchor"]) == 1
            wanted = (case["defect_class"], case["path"], line(text, text.index(case["anchor"])))
        hits = [(h.defect.value, h.file.path, line(h.file.text, h.offset)) for h in run_rules(files, Context())]
        good = [h for h in hits if wanted and h[:2] == wanted[:2] and abs(h[2] - wanted[2]) <= 2]
        seeded, found, alarms = seeded + bool(wanted), found + bool(good), alarms + len(hits) - len(good)
print(json.dumps([seeded, found, alarms]))
"""


def main(checkout: Path) -> int:
    rows = []
    for commit, cases, reported in RUNS:
        command = ["git", "-C", str(checkout), "archive", commit, "src"]
        packed = subprocess.run(command, capture_output=True, check=True).stdout  # noqa: S603
        with tempfile.TemporaryDirectory() as folder:
            with tarfile.open(fileobj=io.BytesIO(packed)) as bundle:
                bundle.extractall(folder, filter="data")
            done = subprocess.run(  # noqa: S603 - runs this repository's own code
                [sys.executable, "-c", PROBE, str((checkout / cases).resolve())],
                env={"PYTHONPATH": str(Path(folder) / "src")},
                capture_output=True,
                text=True,
                check=True,
            )
        seen = json.loads(done.stdout)
        rows.append({"rules": commit, "cases": cases, "seeded_found_alarms": seen, "same": seen == list(reported)})
    sys.stdout.write(json.dumps(rows, indent=2) + "\n")
    return 0 if all(row["same"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
