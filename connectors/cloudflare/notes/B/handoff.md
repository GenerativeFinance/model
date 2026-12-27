# Session B handoff

Security boundary for model#62, #63, #64 and #70. How it works and how to use it: [security.md](security.md).
Everything ran against synthetic data and mocks (`integration: mock`). No real account, token, vault, network or paid call.

## Revisions

| What | Revision |
|---|---|
| Base, `main` | `3a1b4150090506d118f0789d69a2911cb4631b96` |
| Branch | `cf/w5-b-security-assurance` |
| Code that was tested | `65ebe72e50b729768a7ecdf7498bcea0bcdc89c9` |

Sessions A, C, D, E and F are part of the base. Their files were not changed.

## What is new in wave 5

| Part | What |
|---|---|
| Settings (`policy/state.ts`, `policy/connector.ts`) | A change that leaves out nested settings which are set now is refused. After a change, the policy checks that nothing beside it moved. |
| Signatures (`policy/keyring.ts`, `policy/signer.ts`) | A host can hold public keys only. Weak Ed25519 keys are refused. |
| Credentials (`identity/store.ts`, `identity/rotation.ts`) | Rotation, expiry, permission discovery and revocation, against a local store for made-up secrets. |
| Audit (`audit/receipt.ts`, `audit/checkpoint.ts`) | Signed receipts, and signed checkpoints that show a changed, cut or replaced ledger. |
| Posture (`posture/from-inventory.ts`, `posture/review.ts`) | Input from Session C's inventory, checked evidence, and one problem for each cause. |
| Two writers (`audit/lines.ts`) | The register and the checkpoints stay whole when two processes write them. |
| Tests | `ambiguous`, `ledger`, `reserve`, `refusals`, `profile`, `chains`, `writers`, `credentials`, `assurance`, `inventory`, the list of removed safeguards (`safeguards.ts`) and timings (`timing.ts`). |

## How to repeat the checks

Node 22.24, in `connectors/cloudflare`:

```bash
npm ci --ignore-scripts
```

```bash
npm run check
```

```bash
node tests/B/safeguards.ts --jobs 4
```

```bash
node tests/B/timing.ts
```

## Results

Everything here is `integration: mock`, on Linux x86-64, at the revision above.

| Check | Result |
|---|---|
| Connector, `npm run check` | 1,375 tests: 1,370 passed, 0 failed, 5 skipped. Types, generated files and build are clean. |
| Python | 2,140 passed, 0 failed, 132 skipped. Format, lint, types and schemas are clean. |
| All six wave 5 branches merged (A `43f1c90`, C `435a385`, D `c0b887f`, E `b54dbb4`, F `65bf011`) | No text conflict. Connector: 1,507 tests, 1,496 passed, 0 failed, 11 skipped. Python: 2,858 passed, 0 failed, 165 skipped. Types, lint and schemas are clean. |

**Removed safeguards.** The list has 574 removals. 56 are not noticed by a test alone, and `safeguards.json` says why.
For 30 of these another control stands behind. With both removed, the tests notice all 30.
There is no single complete run at the final revision: the longest one was stopped by its limit of two hours. The files
were run in parts at different commits, and each open one was tested or explained and run again. At the final code,
the 71 removals in the files that changed last were run: 62 noticed, 9 explained, 0 open.

**Survivors of wave 4.** Three of the seven were looked at one by one. A plain query on a change and an unreadable body
now have tests. `outgoing.operation` is backed by the comparison in the ledger, which the paired run shows. The other
four (a spent approval that names another plan, forgetting what was seen, later pages of the list of deployments, the
permission of an operation) were not reported as survivors in this wave, and were not looked at one by one.

**Timing** on 4 shared cores, with a fake provider and no network:

| What | Median | 95th percentile |
|---|---|---|
| Allowed read | 7.0 ms | 9.9 ms |
| Refused read | 2.4 ms | 3.6 ms |
| Whole change | 10.0 ms | 13.5 ms |
| Posture of 100 DNS records | 11 ms | 18 ms |
| Posture of 1,000 DNS records | 91 ms | 131 ms |

## Findings

| Finding | Where | State |
|---|---|---|
| The keyring accepted Ed25519 keys of small order. With such a key, one signature fits many documents. The issuer of the key list would have to add it. | `policy/keyring.ts`, since `2ac6f15` | Fixed in `dd854d2` and `e1ccde1` |
| A settings change could remove nested settings that nobody had approved to remove. Whether Cloudflare does that is not documented. | `policy/state.ts` | Refused since `2e15c6d` |
| Checks of 400 DNS records took 3 seconds, and the time grew with the cube of the number. | `posture/rules.ts`, `posture/assess.ts` | Fixed in `70f3eae`: 0.08 seconds |

**Found by Session F** in a review of this branch at `e656946ddbf14922b92b0c409c5eccc29649e443`. It is no independent acceptance.

| Finding | State |
|---|---|
| The Node harness gave `passed` when an `after` hook or a late error failed. | Reproduced, fixed in `e6a4811` |
| A package that pnpm patches still matched the image. | Fixed in `e6a4811` |
| A partial answer of the provider erased a credential. | Fixed in `65ebe72` |
| Two writers could make the checkpoint file unreadable. The register had the same fault. | Fixed in `65ebe72` |
| The advice for `update_ambiguous` could not work. Some Workers and paused queues cannot be updated at all. | Documented, still refused |
| A rotation stops a change that needs another request. The text said the opposite. | Text corrected |
| A ledger of another version is refused like a damaged one. | Documented, no migration |
| `effects` of WAF rules were not read. | Read in `65ebe72`, tested on edited snapshots only |

**Review of Session E's automation**, read only, at the base above (`6988169f524eff4c5dd0b4429091c722e82317c5` and
`75847362300e5f83ad5c5e516c33ce41119c2e3b`). Each point was seen in a run with a mock. Session E says that all five are repaired
in PR 110. This was not checked here.

1. `gateProblems` in `automation/autonomy.ts` never looks at `falseActions`, and lets `NaN` pass.
2. The engine acts first and writes its receipt afterwards. If the receipt cannot be written, the action has happened.
3. Cooldown, daily limit and failure count are lost when the process starts again.
4. The end time of a request is not checked again after the preconditions were read.
5. `supervise` goes on when the list of coverage is empty, or when nobody can tell about unrecorded deployments.

## Not run

| Check | State |
|---|---|
| Independent security review of this branch | `not_run`. Its author may not accept it. |
| Independent labels for the posture cases | `not_run`. The author wrote the rules and the labels. |
| Live Cloudflare, canary, real token permissions | `unavailable`. No credentials, and not authorized. |
| Real vault, real key storage | `unavailable`. |
| Whether a PATCH keeps nested settings that it leaves out | `unavailable`. The documentation is silent, and only a live account could show it. |

## Known limits

- An upload without an answer always needs an operator. The provider's list does not say which request made a version.
- Plans of version 1 trust the handler's state digest. They work in dev only.
- After a failed repair, an operator closes the repair and not the first release: the hold has moved to it.
- `create`, submitting an incident and billing reads are refused.
- If somebody else changes another setting of the same resource during a change, the step stays unknown until a person looks.
- The inventory leaves many questions of the posture rules open. [security.md](security.md#posture-checks) lists them.
- Whoever holds the ledger, the checkpoint file and the noted head together can still rewrite history unnoticed.

## Open requests

1. **Owner: approvals in dev.** Every change needs a person here. model#59 would let some changes in dev pass without one.
2. **A reviewer who did not write this** has to accept or reject it. Good places to begin: `sendStep`, `#open` and
   `settleUnknown` in `policy/ledger.ts`, and `#answered` and `#mentionsAll` in `policy/connector.ts`.
3. **Session C: more fields.** Posture needs `preview_urls`, the public address and CORS of buckets, HSTS, the hosts of
   WAF rules, and whether the target of a DNS record exists.
4. **Session D:** plan every nested setting that is set, or the change is refused.
5. **Sessions C and F:** three converters from inventory to posture exist. All three sessions prefer `posture/from-inventory.ts`.
   C and F remove theirs after this is merged.
6. **Session 04: trust register.** `cloudflare` is missing in the closed list of systems. Until then `audit/register.ts`
   keeps the connector's own.

## Rollback

Revert the commits of this branch. The table `steps` has a new column, so an older version refuses a newer ledger file,
and this version refuses an older one. Keep a backup from before, or begin with a new file and activate the profiles again.
