# Session B handoff

Security boundary for model#62, #63, #64 and #70, and the isolation work for #5, #13, #19 and #44 (Session 4). How the
connector part works: [security.md](security.md). For a reviewer: [evidence for #63](evidence/63.md) and
[for #64](evidence/64.md). Everything ran against synthetic data and mocks (`integration: mock`). No real account, token,
vault, machine, institution, network or paid call.

## Revisions

| What | Revision |
|---|---|
| Base, `main` with PR 114 merged | `862463b16c0d1efc61406a0e97e96f60c8fbd441` |
| Branch | `cf/w6-b-trusted-execution` |
| Code that was tested | `6429552102ff6ee871eb1791e0f851db894f47a1` |

Other sessions' files were not changed.

## What is new in wave 6

| Part | What |
|---|---|
| Removed safeguards (`tests/B/safeguards.ts`, `removals.ts`, `results.ts`) | Each removal has an id of its own. A run can be stopped, split and continued, and its results count for one state of the source only. |
| Archives (`audit/archive.ts`, `src/gefi_model/policy/archive.py`) | The host signs a folder with all chains. A Python program with other code checks it without the ledger. |
| Tables against the chain (`disagreements`, `verify_audit`, `EventLedger.verify`) | All three ledgers find a table that says something else than the audit. |
| Recovery (`audit/migrate.ts`, `audit/lines.ts`, `policy/clock.ts`) | Migration from the version before, only on purpose. A line that was cut short. A clock that jumps. |
| Rotation (`identity/rotation.ts`) | Work that has begun keeps its credential for one minute. |
| Posture (`posture/unavailable.ts`, `posture/from-inventory.ts`) | Names what no reader could see and how severe a finding it may hide. |
| Runner (`src/gefi_model/runner`) | One runner for Python, TypeScript and Rust. A simulated machine host, a check of machine configurations, and [the operator's checklist](../../../../policy/vm-qualification.md). |
| Federated studies (`src/gefi_model/profiles/protocols`) | Terms for each institution, commitments to the set, order of rounds, privacy across studies, withdrawal. |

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
node tests/B/safeguards.ts --report
```

At the root:

```bash
uv run pytest
```

Do not run `tests/isolation` in two folders at once. The runner's tests count every guest on the machine.

## Results

Linux x86-64, at the revision above, `integration: mock`.

| Check | Result |
|---|---|
| Connector, `npm run check` | not finished at this commit |
| Python | ruff, mypy and the schema check are clean. pytest without the guest isolation tests: 2,627 passed, 148 skipped in two parts. The guest isolation tests passed at the merged tree (390) and run once more at the end. |
| With the open branches merged | Sessions A, C, D, E and F at `b39c35d`, `4227a34`, `e05dd9c`, `0cf81d9`, `47c90a7`: no text conflict; ruff, mypy, tsc and the schema check clean; pytest without the guest isolation tests 3,637 passed, 227 skipped, 1 failed. The failure is between Sessions D and F: `test_the_receipt_of_session_f_fits` calls a function that has two new required arguments. Both were told. |
| Attacks | 6,508 cases from 310 patterns: 0 unauthorized provider calls, 0 leaks. 423 legitimate requests: none refused. |
| Signatures and digests | The live comparison of TypeScript with Python at this branch passed in both directions. |

## Removed safeguards

The complete run at this revision has not finished at this commit.

**What this does not show.** The program only takes out conditions that refuse something, and moves limits by one step.
It says nothing about a safeguard that was never written.

## Findings in merged code

Found by this session in its own code, and fixed here.

| Finding | Fixed in |
|---|---|
| All signature tests were skipped, not failed, when our own check of openssl was broken. | `1b0587d` |
| An event ledger with an edited run gave back machine time, cost or attempts. | `e6b0146` |
| A connector ledger did not show an approval that was set back to unused, or a sent step that was set back to pending. | `a6c3d68`, `793e3bd` |
| The same in the authority ledger: approvals, tickets, revocations and the halt. | `0593157` |
| A run journal without its chain was taken over with altered receipts. | `13ff35e` |
| The machine contract did not bind kernel arguments or the ramdisk. | `13ff35e` to `171d1f0` |
| Federated evidence whose own verification had failed still supported `simulation_ran`. | `103245f` |
| Posture gave three false alarms and missed two findings. | `ad60500` |

All ledger findings need write access to the file, which is outside what this code can defend. They matter after damage, a
careless repair or a bad restore.

## Reviews of other sessions

Read only, by an agent. **None is an independent human acceptance.** Every point went to its session with file and line.

| Work | At | Points | State |
|---|---|---|---|
| Session D, PR 109: release gates, plans | `c0b887ff4083fcb744ce0608c99cd30ea6dce56f` | 12, five of them high | Sent. Fixed at `9397d82`, except that a study with a negative gain or one resample is refused only on PR 136. At `d79de81` (PR 136) my reproductions, adapted to two changed document shapes, are refused. |
| Session F: GitHub drafts, publication, MCP server | `47c90a77f` | 6, three of them medium | Sent. A grant that ends during a commit still moves the branch; the forge accepts workflow files; a stranger's review uses up an attempt. No defect found in the MCP server or `peers.py`. |
| Session D, PR 136: release manifest of a specialist | `e05dd9cbf` | 6, four of them medium | Sent. All ten prerequisites count as met with every stage at 0 of 20, with decisions that say "rejected", with a rehearsal of no pack, or with signals last seen in 1999. A release stays disabled in every case. Fixed at `4911860`, where my reproductions are refused. Left to the owner: may the reviewer also approve? |
| Session A, PR 128: specialist runtime | `25383cca` | 6 | All six addressed at `b39c35db6d0a820bc0e609ec907b8cfabeac58df`: 97 of its tests and 17 own probes ran there. The list of number words stays incomplete, as it says itself. |
| Session F, marketplace, on `main` | `62b8ed222e34e6b6835021e58d0012f0e10aa366` | 2 | Sent. An approval names no model, version or purpose. `admit` returns an old record after a withdrawal. |
| Session E, PR 135: monitoring memory, specialist library | `cff42d6baccad18763ec81d2d968b17434d439fe` | 5 | Addressed at `0cf81d984`. The reproduction for a halt that an old decision could end is refused there. The rest was read, not run. |

The high points of PR 109: `exposed_to_fix` and `integration` of a replay are dropped, a regression can be cleared with
the old assessment, `.pytest.ini` can be added by the patch under test, `eval compare` can pass on contaminated or mock
data, and rows without a result count as losses of the baseline.

## Not run

| Check | State |
|---|---|
| Independent review of this branch | `not_run`. Its author may not accept it. |
| A real virtual machine, Apple Silicon host or launcher | `unavailable`. 12 of the 16 steps in the checklist have no command yet. |
| GeFi's own Rust and pytest suites in the runner | `not_run`. |
| Live Cloudflare, canary, real token permissions, real vault | `unavailable`. No credentials, and not authorized. |
| Real institutions, consents or secure aggregation | `unavailable`. A simulation shows no privacy and no cryptography. |

## Unresolved risks

- Whoever holds the ledger, the checkpoint file and the noted head together can rewrite history unnoticed.
- No event names what a grant has read, what a day has cost, or the key of a claim. Edits there are not found.
- A clock that jumped far ahead and wrote an event keeps the operations ledger at `limits_expired`. It needs a restore.
- Hostile code can forge its own test report, and a shared kernel remains. The runner certifies no boundary.
- Differencing between federated rounds is checked for pairs only. A round that supports nothing leaves its privacy cost
  unknown.
- An upload without an answer needs an operator. Plans of version 1 trust the handler's digest and work in dev only.
- If somebody else changes another setting of the same resource during a change, the step stays unknown.
- The author wrote the rules, the attacks and the labels.

## Open requests

1. **Owner: approvals in dev.** Every change needs a person here. model#59 would let some changes in dev pass without one.
2. **A reviewer who did not write this** has to accept or reject it. Begin with the two evidence pages.
3. **Session 1:** list `federated-terms`, `federated-round-record` and `federated-assurance-decision` under Session 4 in
   `ownership.toml`. Session A does not hold that file. Session F was asked.
4. **Session 6:** agree the limits for CPU, memory and disk of a machine.
5. **Order of merging: this branch before Session C's and F's.** Both have removed their own converter on their branches
   and use `posture/from-inventory.ts`. On the shared cases it found everything that theirs did, apart from three false
   alarms.
6. **Session C, more fields:** `preview_urls`, the public address and CORS of buckets, HSTS, the hosts of WAF rules, and
   whether the target of a DNS record exists. `unavailable()` lists them until then.
7. **Session D:** plan every nested setting that is set, or the change is refused.
8. **Trust register:** `cloudflare` is missing in its closed list of systems, so `audit/register.ts` keeps its own.

## Rollback

Revert the commits of this branch. The ledger file keeps its format. An archive, and `machine-contract` documents with the
two new fields, are not read by the version before. A ledger that the new comparison refuses should be looked at before it
is opened with older code, which would accept it.
