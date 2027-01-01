# Connector consumer certification packet

Refs #79, #80, #81, #82, #83, #85, #130 and #131. This packet describes fixture-based tests. The installed,
compatibility and evaluation reports record `integration: mock` and confer no approval to use a real account.

## Consumer checks

- Rehearse a clean native Node install from the connector tarball and its locked production dependencies, plus a clean
  Python 3.12 environment from the wheel and `uv.lock`. Match every advertised MCP input and output schema against the
  public SDK schema exports, applying the connector's documented plain-object projection to input alternatives. The
  runtime must still refuse an invalid alternative. Compare discovery, the four scripted calls, controller identity and reconnect on
  protocol revisions `2025-11-25` and `2025-06-18`.
- `interrupted_worker_listing` returns HTTP headers and a body prefix, then interrupts the response stream. A structured
  refusal must give `response_interrupted` with no data or artifact. `body_stalled` lets the pending read keep waiting.
  The installed probe terminates its own MCP process after sending the read, checks `server_closed`, then starts a
  new session and repeats discovery and a read. No pending result is carried into the new session.
- The support matrix distinguishes the compiled offline MCP catalogue from the full connector's generated API
  reference. The latter covers all 18 tool definitions, some of which require separate provider, policy, storage or
  audit ports. The default package advertises `cf_capabilities`, `cf_events`, `cf_health`, `cf_inspect`, `cf_list`,
  `cf_metrics`, `cf_search` and `cf_verify_identity`. Its capability selection is limited to `R`, `S` and `P`.
  Malformed and repeated startup options fail before discovery. The default package does not offer a deployment,
  rollback, apply or incident-publishing path. [Generated API reference](../../docs/reference/tools.md)
- The Claude Code, Codex CLI, Python and official TypeScript MCP SDK paths use the same local transcript. Claude Code
  uses a scripted local model API and can wait once for the named offline MCP server when discovery is deferred.
  Codex calls the tools through its app server. The packaged Python adapter also runs
  a typed `ToolRequest` from the installed wheel and rejects an unsupported connector contract. An error envelope that
  includes an artifact is rejected before the controller receives any content.

## Phase-by-phase disposition

The exact offline readiness report includes tested counts, threshold denominators, skipped requirements and predecessor
state for each phase. A human independent of the builder must review the applicable evidence before any phase can close.

| Phase | Current offline evidence | Required evidence still pending |
| --- | --- | --- |
| Read-only | 105/105 inventory cases, 1,000/1,000 cross-scope refusals, 120/120 audit receipts, scripted discovery and read compatibility | An approved read-only account, scoped canary outcome, applicable tool-selection and configuration evidence, and independent review |
| Development | 18/18 deploy readbacks, 14/14 recovery drills and 21/21 duplicate-write controls | An isolated authorized lab, sufficient reviewed deployment and duplicate-write cases, and recovery evidence at approved thresholds |
| Security | Offline policy and simulator coverage for refusal, sanitization and denial | Independently labelled cases with measured recall and false positives, finding attribution, and independent adjudication |
| Supervised production | Review and recovery protocols and fixture denials | Owner-approved scoped transactions, independently verified recoveries and refusals, and an owner-reviewed canary |
| Bounded autonomy | Offline monitoring and halt drills | Two independent authorized shadow windows, live scope and cost-cap evidence, and reviewed halt and recovery measurements |

A live Claude Code, Codex or MLX model, its approved configuration and any provider account remain unavailable to these
checks. The local scripting harness can prove interoperability through exercised calls. The development sample remains
below the 20 deploy readbacks and 30 duplicate-write cases required for its gate. Model selection, production
behavior and financial intelligence require separate evidence and approval. All five phases remain open.

## Source identity and replay

Run from a clean `connectors/cloudflare` checkout with cached npm and Python dependencies. Keep output files outside
that checkout so the source checks can resolve the exact Git tree. Open the SDK and wheel report, stack readiness, and
optional scripted-client result together. The reported `revision` and `tree` must agree for the same evaluated build.

```bash
revision="$(git rev-parse HEAD)"
python3 evaluation/installed.py --revision "$revision" > /tmp/installed.json
node evaluation/report.ts --subject=stack --revision="$revision" > /tmp/readiness.json
node docs/reference/generate.ts --check
node docs/runbooks/drill.ts
```

The scripted clients can be repeated with `clients/real_clients.py --core --revision` and the installed executables.
Pass the directory containing the MCP SDK's `node_modules` to `--sdk`. Keep external program availability separate
from the installed Python wheel. [Setup](../../docs/reference/setup.md)

The verified main-push evidence for operating base `c4a217ed5103f66dc2de88c4fdc9a09e3f38c788` binds tree
`e04fbcdba874d832d925ad59e4bd681f0b0b57ca` to attempt 1 of the named workflow. The `check` and `connector` jobs
completed within 10.47 and 4.38 minutes, respectively. A draft's candidate run remains a separate record. The hosted
reporter checks the Actions run, attempt-specific jobs, Git commit object and expected local tree before reporting a pass.
[Hosted main workflow](https://github.com/GenerativeFinance/model/actions/runs/53021709606) · [CI evidence procedure](../../docs/reference/evidence.md#the-hosted-jobs)

The read-only product pin is `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`. Its disclosure,
identity and limits interfaces describe approved definitions, owner-set budgets and shutdown controls. The product pin
supplies no authorization to run the connector. [GeFi intelligence definitions](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/README.md#L3-L22)

For an interrupted local consumer, stop its child and reopen with the pinned artifacts. If a separate authorized operation
might already have acted, preserve its original job identity and reconcile it before any retry. [Interrupted MCP session](../../docs/runbooks/interrupted-client.md)
