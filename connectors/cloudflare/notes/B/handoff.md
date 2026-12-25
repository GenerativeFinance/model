# Session B handoff

Security boundary for model#62, #63, #64 and #70. How it works and how to use it: [security.md](security.md).
Everything ran against synthetic data and mocks (`integration: mock`). No real account, token, network or paid call.

## Revisions

| What | Revision |
|---|---|
| Base, `main` | `26e24168833d643d9a47aad5509d630acd17f31b` |
| Code of this branch that was tested, `cf/w4-b-step-authorization` | `d31a2349cc41834b1d851f66aceb95b264c5e857` |
| Session A, shared change contract, PR 101 (draft) | `3a456516d911af518a66b2dead145c2820b3402f` |
| Session D, release engine, `cf/w4-d-lifecycle` | `28ceb70c5768851e0ca61b0b0ef52f7f835101e1` |
| Session E, agent operations, `cf/w4-e-agent-operations` | `1cf98069d23c82782e6cf98d93a7e488feca40c7` |
| Session C, provenance, `cf/w4-c-resource-provenance` | `b43bf82ccce9dae13dd06515d8f31e28f6ea350e` |
| Session F, all sessions joined, `cf/w4-f-system-qualification` | `e15efcf2e2496e442a5c7400ff02e5ff938954a4` |

Those of A, C, D, E and F are unmerged. They were joined with this branch in a throwaway tree and not changed.

## What is new in wave 4

- Each step of a release is bound to its approval, and several Workers are reserved together (`policy/ledger.ts`).
- The policy reads the state itself, also for five kinds of settings. It no longer takes the handler's word for it.
- All 18 tools have a decision at the time of the call (`tests/B/tools.test.ts`).
- 19 posture rules, with coverage, confidence and what a remedy needs first. The three posture contracts are now version 2.
- 5,020 more attacks, all through Session A's `createConnector().invoke` (`tests/B/attacks-*.test.ts`).

## How to repeat the checks

Node 22.24, in `connectors/cloudflare`, after `npm ci --ignore-scripts`:

```bash
npm run typecheck
```

```bash
node --test tests/B/*.test.ts
```

The comparison with the Python contracts needs `GEFI_MODEL_TREES=<tree>`, after `uv sync --locked` in that tree. Without
it, one test is skipped, not passed.

## Results

Run on 2026-12-25 with Node 22.24.0.

| Check | Result |
|---|---|
| Tests of Session B | 129 passed, 1 skipped. The skipped one passed in a run with `GEFI_MODEL_TREES`. |
| New attacks (`tests/B/attacks-*.test.ts`) | 5,020 cases: 1,803 on approvals, 769 on steps, 918 on releases, 1,530 on tools |
| Attacks of wave 2 (`tests/B/adversarial.test.ts`) | 1,488 cases |
| Unauthorized provider calls, unauthorized effects, leaked credentials, refusals without a record | 0 in all of them |
| Posture cases | 80 faulty and 62 sound ones: 88 of 88 expected findings, none extra |
| Root checks (ruff, mypy, schemas, pytest) | passed: 1,537 passed, 117 skipped for tools or trees that are not here |
| Joined with A, C, D, E and F: tests of A and C | 656 passed, 3 skipped |
| Joined with A, C, D, E and F: tests of D and E | 290 passed, 6 skipped |
| Joined with A, C, D, E and F: tests of F | 216 passed |
| Joined with A, C, D, E and F: tests of B | 129 passed, 1 skipped |

**Removed safeguards.** One check at a time was deleted from a copy, and the tests had to fail. The author chose the list,
so it does not prove that nothing is missing.

| List | Noticed | Not noticed |
|---|---|---|
| Wave 4, 92 checks | 86 | 6 |
| Wave 2, 95 checks | 94 | 1 |

The seven are second lines. Each one stands behind another check that refuses the same request first:

- a spent approval that names another plan (the plan's own digest decides before);
- `outgoing.operation` in `#sendStep` (the ledger compares the operation and the body);
- forgetting what was seen after a change (the step and its earlier state no longer fit);
- the later pages of the list of deployments, and a query on a change (Session A's gateway refuses both);
- a body that cannot be read back (its digest is missing, so no step with a body fits);
- the permission of an operation in the list of a change (the credential port checks it again).

## Not run

| Check | State |
|---|---|
| Independent security review | `not_run`. An agent of this session attacked the code twice. That is no acceptance, because the author chose it. |
| Independent labels for the posture cases | `not_run`. The author wrote both the rules and the labels, so the numbers say nothing about real accounts. |
| Live Cloudflare, canary, real token permissions | `unavailable`. Permission names are candidates from model#60. |
| Real vault, real key storage | `unavailable`. Only a synthetic vault exists. |
| Real snapshots of Session C as input for `cf_assess` | `not_run`. The tests use synthetic ones in the shape of `posture/model.ts`. |

## What the attacks by an agent found

The first round found nine faults: one critical, three serious and five smaller ones. All are fixed, and `tests/B/review.test.ts` has a test for each.

- A handler could show an approved body and send another one. The policy now reads the bytes that leave.
  Session A also copies the body once in PR 101.
- A read of a database schema could carry any statement. Now only one fixed query may leave.
- Other faults: a release that went on beside a crashed step, a repair that freed the environment without doing anything,
  a change that somebody undid and that then counted as never made, a success that nobody checked, an exception that
  covered too many resources, a settings body that did more than its approved state, and refusals without a reason in the
  record.

The second round found no way to send a step that was not approved. It led to four smaller fixes: a look now settles a
crashed step, a plan without steps cannot hide a lost answer, the record names what was really sent, and a call that sent
nothing counts as cancelled.

## Known limits

- An upload without an answer always needs an operator. The provider's list does not say which request made a version.
- Plans of version 1 trust the handler's state digest. They work in dev only.
- **Settle this before any live use.** Cloudflare's documentation does not say whether a settings change keeps the nested
  fields that it leaves out, for example the sampling rate next to `observability.enabled`. If it does not, an approved
  change also removes them.
- After a failed repair, an operator closes the repair and not the first release: the hold has moved to it.
- `create`, submitting an incident and billing reads are refused.
- A change of a setting that a plan does not cover, in the same resource, does not stop the plan.

## Open requests

1. **Owner: approvals in dev.** Every change needs a person here. model#59 would let some changes in dev pass without one.
2. **A reviewer who did not write this** has to accept or reject it. Good places to begin: `sendStep`, `#open` and
   `settleUnknown` in `policy/ledger.ts`, and `#answered` in `policy/connector.ts`.
3. **Session 04: trust register.** Please add `cloudflare` to the closed list of systems of PR 90. Until then
   `audit/register.ts` keeps the connector's own.

## Rollback

Revert the commits of this branch. The ledger file has new tables, so an older version refuses to open a newer file.
Keep a backup from before, or begin with a new file and activate the profiles again.
