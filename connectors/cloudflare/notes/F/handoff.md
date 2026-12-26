# Session F handoff

Refs #42, #79, #80, #81, #82, #83, #85 (epics #54, #55, #56). `integration: mock` throughout.

| Read | For |
| --- | --- |
| [report.md](report.md) | Revisions, test matrix, skips, findings and the recommended order |
| [issues.md](issues.md) | All 78 open issues: code, merge, criteria and what is missing |
| [pull-requests.md](pull-requests.md) | The open pull requests, and the ones that wave 2 looked at |

## What is here

| Issue | Folder | Content |
| --- | --- | --- |
| #81 | `simulator/` | Operations with permissions, state, paging, faults, GraphQL, versions and rollouts. An unknown request is refused, and there is no way to the network |
| #79 | `mcp/` | MCP server over standard input and output. `compose.ts` joins the real handlers of A, C, D and E with B's policy; `offline.ts` starts the reading part |
| #80 | `clients/` | Python bridge, local model host, `local_agent.py` for whole tasks, controller bridge, recorded client runs |
| #82 | `evaluation/` | Scorecards for the core and the full connector, five gates, drift check, `integrate.py`, `python.sh` |
| #42 | `evaluation/scientific.py`, `evaluation/decisions.py` | S0 to S5 scoring, holdout custody, and five separate decisions |
| #83 | `docs/reference/` | Handbook. `tools.md` is generated and every example is run |
| #85 | `docs/runbooks/` | Seven runbooks and a program that rehearses them |
| All | `tests/F/harness/stack.ts` | The full connector as one test object. `serve-stack.ts` offers it to Python |

## Commands

In `connectors/cloudflare`:

```bash
npm run check
```

From the root, for the connector's Python files:

```bash
./connectors/cloudflare/evaluation/python.sh
```

The whole matrix is in [report.md](report.md#test-matrix).

## When a session pushes

1. Read the difference to the old pin. Search it for input, output, processes and network.
2. Set `sha`, `reviewed_sha` and `review` in `evaluation/pins.json`. `foreign` names older commits of Session F that a branch carries.
3. Run `integrate.py`, fix only files of Session F, and report the rest to its owner.
4. Run `node docs/reference/generate.ts` if the contract, register or a handler changed.

## Next

1. Independent review, first of `simulator/provider.ts` (does it refuse enough?), `evaluation/gates.ts` and
   `evaluation/decisions.py` (can a mock pass?), and `mcp/compose.ts` (can a tool appear that policy does not admit?).
2. Somebody other than Session F writes and keeps the holdouts for tool choice, configuration questions and S3.
3. After the merge of A to E, set `base` in the pins to the new `main`.

## Rollback

Close the pull request and delete the branch. No resource was created. Files of other sessions on this branch come from merges
of their branches and are unchanged.
