# Session F handoff

Refs #12, #14, #16, #42, #43, #45, #79 to #83, #85 (epics #54, #55, #56). `integration: mock` throughout.

| Read | For |
| --- | --- |
| [report.md](report.md) | Revisions, test matrix, skips, findings and the recommended order |
| [issues.md](issues.md) | All 78 open issues: code, merge, criteria and what is missing |
| [pull-requests.md](pull-requests.md) | The drafts of wave 5, and older ones as a record |
| [docs/STATUS.md](../../../../docs/STATUS.md) | The whole repository on one page |

## What is here

| Issue | Folder | Content |
| --- | --- | --- |
| #81 | `simulator/` | Operations with permissions, state, paging, faults, GraphQL, versions and rollouts. An unknown request is refused, and there is no way to the network |
| #79 | `mcp/` | MCP server over standard input and output. `compose.ts` joins the real handlers of A, C, D and E with B's policy; `evidence.ts` turns a scan into input for `cf_assess`; `offline.ts` starts the reading part |
| #80 | `clients/` | Python bridge, local model host, `local_agent.py` for whole tasks, controller bridge, recorded client runs |
| #82 | `evaluation/` | Scorecards for the core and the full connector, five gates, drift check, `integrate.py`, `python.sh` |
| #42 | `evaluation/scientific.py`, `evaluation/decisions.py` | S0 to S5 scoring, holdout custody, and five separate decisions |
| #43 | `evaluation/marketplace.py` | Which version of a specialist may be offered to a tenant for a purpose. The shelf is empty |
| #12, #45 | `src/gefi_model/controller`, `pilots/rehearsal.py` | Supervised drafts on a local forge, leases, recovery, three rehearsals (`gefi-model rehearse`) |
| #16 | `src/gefi_model/profiles/typescript` | Rules and change reader, with blind scores |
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
3. When B's `posture/from-inventory.ts` (114) is merged, call it from `mcp/evidence.ts` and delete the own copy.
4. After the merge of A to E, set `base` in the pins to the new `main`.
5. Connect `Marketplace` to Session E's `eligibility` and `DatasetStore` through `knowledge/offer.py` (110). `tests/F/offer_test.py` already does so with invented data.

## Rollback

Close the pull request and delete the branch. No resource was created. After a merge, revert it. A controller journal that
the new version opened has more tables; the old version does not know them, so keep a copy of the file before the upgrade.
