# Session F handoff

Refs #79, #80, #81, #82, #83, #85 (epics #54, #55, #56). `integration: mock` throughout.

Read [report.md](report.md) for the state of all sessions and [pull-requests.md](pull-requests.md) for the other pull requests.

## What is here

| Issue | Folder | Content |
| --- | --- | --- |
| #81 | `simulator/` | 85 operations with permissions, state, paging, faults, GraphQL, versions and rollouts. An unknown request is refused, and there is no way to the network |
| #79 | `mcp/` | MCP server over standard input and output. `connector.ts` offers Session A's catalogue; `offline.ts` starts it with the simulator |
| #80 | `clients/` | Python bridge, local model host, controller bridge, configurations, recorded client runs |
| #82 | `evaluation/` | Scorecards, the five gates, drift check, `integrate.py` for commits of all sessions |
| #83 | `docs/reference/` | Handbook. `tools.md` is generated and every example is run |
| #85 | `docs/runbooks/` | Seven runbooks and a program that rehearses them |

## Revisions

| What | Commit |
| --- | --- |
| Base | `main` at `3ce8c2fbb427fb8c7553d3a1e47f3f77c5229e89` |
| Needs | Session A, PR 91, at `8ea8a515a0d27570d34265653b1c1f81b57296a2` |
| Tested with | the pins in `evaluation/pins.json` |

## Commands

Alone, tests that need another session are skipped and say which file is missing:

```bash
node --test "connectors/cloudflare/tests/F/**/*.test.ts"
```

Everything joined, in a throwaway folder:

```bash
python3 -I evaluation/integrate.py --pins evaluation/pins.json --tooling FOLDER_WITH_NODE_MODULES
```

## When a session pushes

1. Read the difference to the old pin. Search it for input, output, processes and network.
2. Set `sha`, `reviewed_sha` and `review` in `evaluation/pins.json`.
3. Run `integrate.py`, fix only files of Session F, and report the rest to its owner.
4. Run `node docs/reference/generate.ts` in the joined tree if the contract or register changed.

## Next

1. Replace the stand-in handler in `tests/F/integration/full-stack.test.ts` with Session D's, once B and D share a plan format.
2. Somebody other than Session F writes and keeps the holdouts for tool choice and configuration questions.
3. Independent review, first of `simulator/provider.ts` (does it refuse enough?) and `evaluation/gates.ts` (can a mock pass?).

## Rollback

Close the pull request and delete the branch. Nothing outside the listed folders was changed, and no resource was created.
