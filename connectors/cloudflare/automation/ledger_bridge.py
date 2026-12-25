"""Applies the commands of `ledger.ts` to the operational ledger of GeFi Model. It keeps no state of its own.

`Operations` comes from the host, with the operator's signed limits and keys. Every refusal is the ledger's own. Handing
over the same commands again changes nothing, so a crash between two commands is repaired by sending them all again.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from gefi_model.canonical import digest
from gefi_model.contracts.common import Integration
from gefi_model.ops.common import Refused
from gefi_model.ops.contracts import AttemptFinished, AttemptStarted, Checkpoint, Usage
from gefi_model.ops.service import Operations

FIELDS = {
    "start": {"op", "repo", "task_id", "run_id", "about"},
    "checkpoint": {"op", "run_id", "stage", "state_digest"},
    "finish": {"op", "run_id", "outcome", "usage"},
    "halt": {"op", "cause"},
}
CAUSES = {"operator", "limit", "stale_worker", "integrity"}


def apply(
    operations: Operations,
    commands: Iterable[Mapping[str, Any]],
    evidence: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    may_halt: bool = False,
) -> list[str]:
    """Returns `applied` or `known` for each command. `evidence` maps a digest to its document, which is checked."""
    for name, document in (evidence or {}).items():
        if digest(dict(document)) != name:
            raise Refused("event_invalid")
    done: list[str] = []
    stored: dict[str, list[Checkpoint | AttemptFinished]] = {}
    position: dict[str, int] = {}
    for command in commands:
        op = command.get("op")
        if not isinstance(op, str) or set(command) != FIELDS.get(op):
            raise Refused("event_invalid")
        if op == "halt":
            if not may_halt or command["cause"] not in CAUSES:
                raise Refused("event_invalid")
            operations.emergency_halt(command["cause"])
            done.append("applied")
            continue
        run_id = str(command["run_id"])
        if op == "start":
            # Reading checks the whole chain, so it happens once for each run. The ledger itself refuses a second end.
            known = [e for e in operations.events.events() if e.correlation and e.correlation.run_id == run_id]
            stored[run_id] = [e.body for e in known if isinstance(e.body, Checkpoint | AttemptFinished)]
            position[run_id] = 0
            if not known:
                about = dict(command["about"])
                operations.start_run(
                    repo=command["repo"],
                    task_id=command["task_id"],
                    run_id=run_id,
                    integration=Integration.MOCK,
                    **about,
                )
                done.append("applied")
                continue
            body, correlation = known[0].body, known[0].correlation
            if not isinstance(body, AttemptStarted) or correlation is None:
                raise Refused("event_invalid")
            if (correlation.repo, correlation.task_id) != (command["repo"], command["task_id"]):
                raise Refused("event_invalid")
            if any(getattr(body, name, None) != value for name, value in command["about"].items()):
                raise Refused("event_invalid")
            done.append("known")
            continue
        if run_id not in position:
            raise Refused("attempt_unknown")
        # Commands of one run come in order. What the ledger already holds must be the beginning of them.
        past = stored[run_id]
        at = position[run_id]
        position[run_id] = at + 1
        if op == "checkpoint":
            wanted: Checkpoint | AttemptFinished = Checkpoint(
                stage=command["stage"], state_digest=command["state_digest"]
            )
        else:
            wanted = AttemptFinished(outcome=command["outcome"], usage=Usage(**command["usage"]))
        if at < len(past):
            if past[at] != wanted:
                raise Refused("attempt_closed" if isinstance(past[-1], AttemptFinished) else "event_invalid")
            done.append("known")
        elif isinstance(wanted, Checkpoint):
            operations.events.checkpoint(run_id, wanted.stage, wanted.state_digest)
            done.append("applied")
        else:
            operations.events.finish(run_id, wanted.outcome, wanted.usage)
            done.append("applied")
    return done
