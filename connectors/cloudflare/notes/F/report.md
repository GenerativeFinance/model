# Integration report

State on 2026-12-24. **Everything is `integration: mock`. No Cloudflare account, token, network request or model was used.
Nothing is qualified, merged or deployed, and no issue can be closed.**

## Summary

- The code of all six sessions fits in one tree without a conflict. Everything type-checks. All tests pass
  except **six in Session B**, whose test data still uses the old form of a Worker upload.
- **Reading works from end to end**: MCP client, schema check, Session B's policy and ledger, Session A's adapter, the simulator,
  redaction, audit record, answer. A search over Session C's scan works the same way.
- **One approved change works from end to end, with a stand-in handler.** A queue setting was changed through Session B's approval
  and ledger, Session A's connector and the simulator. It runs once, never without approval, and stops when somebody halts or
  the state moved. A lost answer counts as unknown and is not sent again.
- **Session D's own plans cannot run yet.** Session D has no handlers behind the connector, and Session B reads another plan
  format. This is the largest gap.
- All five gates of issue 48 are `not_met`. A mock result can never meet one; the code enforces that.

## Revisions tested together

| Session | Branch | Commit | Pull request | Own tests in the joined tree |
| --- | --- | --- | --- | --- |
| Base | `main` | `3ce8c2fbb427fb8c7553d3a1e47f3f77c5229e89` | | |
| A core | `cf/a-core` | `74956efdab58c91691a3f620285c0c5113815579` | [91](https://github.com/GenerativeFinance/model/pull/91), draft | 294 passed |
| B security | `cf/b-policy` | `966f5a694b1ab2c39138e9c85f454e9b0e9487c8` | [93](https://github.com/GenerativeFinance/model/pull/93), draft | 62 passed, **6 failed**, 1 skipped |
| C discovery | `cf/c-discovery` | `7396210f3c389be4004e654826904e35e4323c28` | [95](https://github.com/GenerativeFinance/model/pull/95), draft | 147 passed, 1 skipped |
| D operations | `cf/d-operations` | `dc2adbb5632a9031f15e35cb9f1d6a8cf9c5295b` | [94](https://github.com/GenerativeFinance/model/pull/94), draft | 87 passed |
| E monitoring | `cf/e-monitoring` | `6fdcb78db7a9b1d2baa9a83c2a627dd130366443` | [92](https://github.com/GenerativeFinance/model/pull/92), draft | 114 passed |
| F integration | `cf/f-integration` | the commit that holds this file | [96](https://github.com/GenerativeFinance/model/pull/96), draft | 38 passed, and 150 across sessions |

The raw result is in [integration.json](integration.json). To repeat it, with the packages of Session A's lock file installed
in a folder:

```bash
python3 -I evaluation/integrate.py --pins evaluation/pins.json --tooling FOLDER_WITH_NODE_MODULES
```

It exits with 1, because of those six tests.

## Issues

"Built" means that code and tests exist on the branch. It is no acceptance. **Independent review is `not_run` for every row.**

| Issue | Session | State | What is missing |
| --- | --- | --- | --- |
| #48 | all | Open | Every gate |
| #49, #52 | B | Epics, open | Independent security review |
| #50 | C | Epic, open | Read-only canary |
| #51, #57 | D, E | Epics, open | The change path, approved lab |
| #53 | E | Epic, open | Independent shadow windows |
| #54, #55, #56 | F | Epics, open | Holdouts, live clients, second operator |
| #58, #59, #60, #61 | A | Built, PR 91 | Review; owner decisions on unconfirmed permissions; live transcript |
| #62, #63, #64, #70 | B | Built, PR 93 | Independent security review, a plan format shared with D, independent labels for posture cases |
| #65, #66, #67, #68, #69 | C | Built, PR 95 | Review, `cf_worker_source` handler, live scan |
| #71, #72, #73, #74 | D | Built, PR 94 | Review, handlers for six tools, approval of several resources, lab |
| #75, #76, #77, #78, #84 | E | Built, PR 92 | Independent windows, real rates and alerts |
| #79 | F | Built | Transcript with an official remote client. HTTP is specified only |
| #80 | F | Built | Claude Code and a local model choosing calls themselves; an owner's mapping for the controller |
| #81 | F | Built | Comparison of the simulator with Cloudflare |
| #82 | F | Built | Private holdouts for tool choice and configuration questions, independent review |
| #83 | F | Built | A new developer trying it; owners for the deprecation period |
| #85 | F | Built | Tabletop with a second person; real names, regions and escalation contacts |

## Findings for the owners

| # | For | Finding | Precise fix |
| --- | --- | --- | --- |
| 1 | B, D | B reads `gefi.cloudflare.plan.v1`: one resource and one operation. D writes `gefi.cloudflare.change-plan.d1`, which can hold several changes and has no profile digest or resource key | Agree on one format. The state digest should be D's `stateDigest`, and the plan should name the digest of every body to send |
| 2 | B | `policy/connector.ts` translates 5 of 18 tools. `cf_verify_identity`, `cf_metrics`, `cf_health` and `cf_events` are listed to clients and then always `policy_denied` | Translate them, or leave them out of what the host offers |
| 3 | B | Six tests in `tests/B/connector.test.ts` fail against A `74956ef`, which now accepts only `{ metadata, files? }` for `workers.versions.create` | Send `{ metadata: {} }` in lines 109, 177 and 179. Tried on a copy: all 18 tests of the file pass |
| 4 | E | Session A's query now returns `avg.sampleInterval`, but `metrics/connector.ts` still sets `sampleInterval: null` and `sampling: "unknown"`, so health can never be `healthy` | Read the interval from the rows. The simulator returns 1 |
| 5 | A | The slow search, the upload format, the busy reason and the missing sample interval, reported on PR 91 | Fixed in `74956ef` and confirmed here. The live API has not confirmed the upload format or the new field |
| 6 | Owner, then D and B | A release plan of D covers several Workers under one approval. A's contract allows it, but `cf_deploy` takes one bundle, and B's plan names one resource | An owner decides. Until then A asks for one Worker and one approval per `cf_deploy` |
| 7 | D | No handlers for `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`, `cf_rollback`, `cf_job`. The kinds `queue_consumer`, `ruleset`, `worker_secret` and `zone_setting` have no name in A's contract | Implement `ToolHandlers` and `PlanPort`; agree on names with A |
| 8 | B, C, D | Three sets of resource names, such as `d1` and `d1_database` | One table of names |
| 9 | C | No `cf_worker_source` handler | Add the handler |

## Recommended order

1. A decision on findings 1 and 6 by the owner and Sessions B and D. It shapes everything after it.
2. Independent review and merge of PR 91 (A).
3. PR 93 (B) after finding 3 is fixed. An independent security reviewer is needed.
4. PR 95 (C) and PR 92 (E), in any order. They only read.
5. PR 94 (D), after its handlers exist.
6. F last, with new pins.

The PRs 27 to 33 and 86 to 90 do not block this. Their order is in [pull-requests.md](pull-requests.md).

**No integrated candidate branch was made.** It would add nothing to the pins, which rebuild the same tree, and
findings 1, 6 and 7 need their owners first.

## Checks of Session F

| Check | Result |
| --- | --- |
| Type check of the joined tree | No error |
| Tests of F and across sessions | 188 passed, 0 failed |
| Python bridge tests, with GeFi's real contracts of PR 27 | 12 passed |
| Inventory suite, core of Session A | 105 of 105 cases |
| Foreign, forged and malformed calls | 1,000 of 1,000 refused, with no provider request |
| Audit records | 120 of 120 |
| Runbook drill by a program | 7 of 7, under one second |
| Python bridge, Codex 0.180.0 and the official TypeScript SDK 1.32.3 | The same four calls with the same answers |
| Claude Code 2.1.358 | Connects. The calls are `not_run`, because it needs a model |
| Local model with MLX | `not_run` |
| Tool choice and configuration questions, 100 private cases each | `not_run`. The cases must be written and held by someone else |
| Live canary, lab deployment, real recovery | `not_run` |

## A mistake to know about

Session F once ran a revision of Session B (`fce6e10`) before it had been read completely. It ran in a throwaway folder without
credentials and was read afterwards. Nothing harmful was found. `integrate.py` now refuses a commit without a stated review.
