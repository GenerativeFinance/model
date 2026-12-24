# Engineering controller

The controller (issue #12) moves one task at a time from intake to a person's decision. It keeps everything in a local
SQLite journal, so it can stop at any point and continue later.

```mermaid
stateDiagram-v2
  [*] --> received
  received --> scoped
  scoped --> planned
  planned --> authorized: operator
  authorized --> proposed: lease holder
  proposed --> tested
  tested --> reviewed: another identity
  reviewed --> awaiting_human
  awaiting_human --> accepted: operator
  awaiting_human --> rejected: operator
  proposed --> authorized: failed or interrupted
  tested --> authorized: review not approved
```

From any active state a task can also end as `cancelled`, `timed_out`, `superseded` (the base or issue changed) or
`failed` (no attempts left). `controller/states.py` holds the full table.

## Guarantees

| Guarantee | How |
|---|---|
| One writer per path | A lease covers the plan's writable paths. Overlap is refused across tasks and processes, ignoring case |
| No stale writer | Each lease has a new, higher fencing token, checked on every call and again when a result returns |
| No command runs twice | An operation is committed as started before it runs. After a crash it becomes `interrupted`. A retry is a new, counted attempt |
| Approvals bind exact bytes | Authorization names the plan and test manifest. The decision names the packet, and through it the patch and base |
| No self-review | Writer, evaluator and operator must have different names |
| Tamper evidence | Events form a hash chain. Documents are stored under their digest |
| No GitHub writes | The client can only send GET requests to one host, and accepts no credential |

## What is not guaranteed

- **Identity.** Names are claims. Anyone who can run the tool as you can name an operator. Every decision records
  `identity_assurance: claimed`.
- **Tamper proofing.** Someone who can edit the journal could rebuild the whole chain. Keep the digest of a packet
  somewhere else if that matters.
- **Exactly-once effects.** A command that was running during a crash may have finished. The controller does not know, so
  it reports the attempt as interrupted and does not count it as a pass.
- **Containment.** The controller trusts the executor's report about isolation and shows it. It does not check it.

## Commands

```bash
uv run gefi-model intake --issue 113 --operator you --path platform/packages/calc --test "suite::case" --out work/113
uv run gefi-model task submit work/113/task.json --snapshot work/113/snapshot.json
uv run gefi-model task scope <task-id>
uv run gefi-model task plan <task-id> --manifest manifest.json
uv run gefi-model task authorize <task-id> --operator you --plan-digest <digest> --manifest-digest <digest>
uv run gefi-model task status
uv run gefi-model task verify
```

List yourself under `operators` in `gefi-model.toml`. Only `intake` uses the network.

The command line stops at authorization, which is plan-only mode. Proposing, testing and reviewing need components from
other sessions, and are available through the Python API. Use `task export`, `task decide`, `task cancel`,
`task recover` and `task log` for the rest of the life cycle.

## Component status

| Component | Session | Used now |
|---|---|---|
| Planner | Repository (#11) | Template, mock |
| Executor | Isolation (#13) | Scripted, mock |
| Evaluator | Evaluation (#6) | Scripted, mock |
| Inference | Inference (#10) | None |

Once a mock takes part, the task is marked `mock` for good, and its packet lists that as a qualification blocker.
