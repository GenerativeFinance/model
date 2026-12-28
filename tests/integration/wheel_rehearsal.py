"""Rehearse the specialist twice with an installed wheel, each time from nothing. Run it outside the checkout.

    python wheel_rehearsal.py PATH_TO_GEFI_MODEL

It uses the standard library only, so it cannot pick up the checkout's modules. integration: mock
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


def call(program: str, config: Path, *words: str, code: int = 0) -> Any:
    done = subprocess.run(
        [program, "--config", str(config), *words], capture_output=True, text=True, timeout=120, cwd=config.parent
    )
    if done.returncode != code:
        raise SystemExit(f"{words}: exit {done.returncode} instead of {code}\n{done.stdout}{done.stderr}")
    return json.loads(done.stdout or done.stderr)


def once(program: str, folder: Path) -> tuple[str, int]:
    config, task, answer = folder / "c.toml", folder / "task.json", folder / "answer.json"
    config.write_text(f'state_dir = "{folder / "state"}"\noperators = ["operator-1"]\n')
    task.write_text(json.dumps(call(program, config, "specialist-rehearsal", "example", "run-1")))
    call(program, config, "specialist-readiness", "check", "rehearse")
    run = ("specialist-rehearsal", "run", str(task))
    off = call(program, config, *run, code=1)
    local = call(program, config, *run, "--backend", "local", code=1)
    denied = call(program, config, *run, "--backend", "fixture", code=1)
    if [found["calls"] for found in (off, local, denied)] != [0, 0, 0]:
        raise SystemExit("a refusal made a call")
    grant = call(program, config, "specialist-rehearsal", "authorize", str(task), "--operator", "operator-1")["grant"]
    began = time.perf_counter()
    done = call(program, config, *run, "--backend", "fixture", "--grant", grant, "--answer", str(answer))
    spent = round((time.perf_counter() - began) * 1000)
    again = call(program, config, *run, "--backend", "fixture")
    if not (answer.exists() and again["repeated"] and again["record_digest"] == done["record_digest"]):
        raise SystemExit("the second start is not the first one's record")
    return done["record_digest"], spent


def main(program: str) -> None:
    program = str(Path(program).absolute())  # Not resolved: a link in an environment is what makes it that one.
    with tempfile.TemporaryDirectory(prefix="gefi-wheel-") as name:
        ends = []
        for place in ("first", "second"):
            folder = Path(name) / place
            folder.mkdir(mode=0o700)
            ends.append(once(program, folder))
    if ends[0][0] != ends[1][0]:
        raise SystemExit("two clean runs gave two records")
    print(json.dumps({"ok": True, "integration": "mock", "record_digest": ends[0][0], "ms": [end[1] for end in ends]}))


if __name__ == "__main__":
    main(sys.argv[1])
