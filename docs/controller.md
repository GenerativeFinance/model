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
| No patch steers its own tests | A protected test, or a file that decides how tests run (`conftest.py`, `package.json`, `vitest.config.ts`), is refused. The authorized plan can name such a file exactly; a folder is not enough |
| Tamper evidence | Events form a hash chain. Documents are stored under their digest |
| No GitHub writes | The client can only send GET requests to one host, and accepts no credential |
| No duplicate effects | A branch, commit, draft or notice has a key made of the task and the packet. It is recorded before it is sent, and the forge is asked before it is sent again |
| No merge or approval | `ports.Forge` has no method for it, nor for marking ready, deleting or rewriting history |
| No infrastructure change | The capability enum has reading and planning only. The connector's own policy decides each call again |

## What is not guaranteed

- **Identity.** Names are claims. Anyone who can run the tool as you can name an operator. Every decision records
  `identity_assurance: claimed`.
- **Tamper proofing.** Someone who can edit the journal could rebuild the whole chain. Keep the digest of a packet
  somewhere else if that matters.
- **Exactly-once effects.** A command that was running during a crash may have finished. The controller does not know, so
  it reports the attempt as interrupted and does not count it as a pass.
- **Containment.** The controller trusts the executor's report about isolation and shows it. It does not check it.

## From a reviewed packet to a draft

`controller/publication.py` works against a forge. The only one in this repository is `adapters/mocks/forge.py`, a local bare
Git repository without a remote. There is no adapter that writes to GitHub.

1. An operator permits one exact packet. Another packet, a withdrawn permit or a moved base is refused.
2. `publish` makes a branch, a commit and a draft. A repeated call or a crash at any point makes no second one.
3. `intake` reads reviews and CI. Their text is untrusted, and only findings about the current commit count.
4. `revise` starts a new, counted attempt under a new lease. A later packet needs its own permit.

`controller/attention.py` lists what a person should look at: expired leases, abandoned tasks, overlapping work, effects whose
result is unknown, and pull requests whose task has ended. It changes nothing.

`controller/infrastructure.py` asks the Cloudflare connector. The task, the plan step, the operator's grant and the connector
have to agree. A grant names the agent, the tools, the profile and a number of calls. The connector does not know the grant,
so it never replaces a decision there. See [ADR 0004](adr/0004-infrastructure-capabilities.md).

`ports.RunGate` puts session 4's operating limits around each run: machine time, tries, health and the emergency halt.

## Rehearsal

```bash
uv run gefi-model rehearse --help
```

It takes three invented tasks, a dependency upgrade, a documentation change and a repair, from intake to a draft on the local
forge, with one failed CI run and one revision. A `simulated-operator` stands in for the person who authorizes the plan and
permits the draft. Nobody stands in for the reviewer or for the final decision, so each run stops there. Everything is marked
`mock`, the candidate patches come from the case file, and no result says how well a model repairs code.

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

| Component | Session | What can be plugged in | Without a model or a certified machine |
|---|---|---|---|
| Planner | Repository (#11) | Session 2's index planner, through `controller/planning.py` | Works |
| Writer | Inference (#10) | A local model, through `controller/writer.py` | Scripted answers only, mock |
| Executor | Isolation (#13) | Session 4's executor | The pilot's sandbox, which is a stopgap |
| Evaluator | Evaluation (#6) | Session 5's replay evaluator, not in `main` yet | Mock replay |
| Operating limits | Isolation (#24) | `ops.Operations`, through `ports.RunGate` | Works |
| Infrastructure | Connector (#80) | The connector's Python client | Simulated provider, mock |
| Forge | Workspace (#12) | None that writes to GitHub | Local bare repository, mock |

Once a mock takes part, the task is marked `mock` for good, and its packet lists that as a qualification blocker.

The journal has schema version 2. Opening a journal of version 1 adds the new tables and changes nothing in it. An older program
then refuses it. Any other version is refused.
