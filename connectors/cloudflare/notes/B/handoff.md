# Session B handoff

Security boundary for model#62, #63, #64 and #70, and the isolation work for #5, #13, #19 and #44 (Session 4). How the
connector part works: [security.md](security.md). For a reviewer: [evidence for #63](evidence/63.md) and
[for #64](evidence/64.md). Everything ran against synthetic data and mocks (`integration: mock`). No real account, token,
vault, machine, institution, network or paid call.

## Revisions

| What | Revision |
|---|---|
| Base of wave 6, `main` with PR 114 | `862463b16c0d1efc61406a0e97e96f60c8fbd441` |
| `main` with PR 138, this branch up to `2f13199` | `6c130a1319c97e56df4b4f344ae10ed0c06f3145` |
| Branch | `cf/w6-b-trusted-execution` |
| Code that was tested | `7a8d14298d78dbeb48a4744488e4c7fd27eb3ea3` |

PR 138 was merged before the last nine commits. The safeguard results, model#132 and the posture fix `d2223e2` are in the
second pull request of this branch. Other sessions' files were not changed.

## What is new in wave 6

| Part | What |
|---|---|
| Removed safeguards (`tests/B/safeguards.ts`, `removals.ts`, `results.ts`) | Each removal has an id of its own. A run can be stopped, split and continued, and its results count for one state of the source only. |
| Archives (`audit/archive.ts`, `src/gefi_model/policy/archive.py`) | The host signs a folder with all chains. A Python program with other code checks it without the ledger. |
| Tables against the chain (`disagreements`, `verify_audit`, `EventLedger.verify`) | All three ledgers find a table that says something else than the audit. |
| Recovery (`audit/migrate.ts`, `audit/lines.ts`, `policy/clock.ts`) | Migration from the version before, only on purpose. A line that was cut short. A clock that jumps. |
| Rotation (`identity/rotation.ts`) | Work that has begun keeps its credential for one minute. |
| Posture (`posture/unavailable.ts`, `posture/from-inventory.ts`) | Names what no reader could see and how severe a finding it may hide. |
| Backup and restore (`src/gefi_model/ops/publish.py`, model#132) | A run deletes only its own folder, holds a lock for its target, and replaces nothing. |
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
| Connector, `npm run check` | 1,524 tests: 1,519 passed, 0 failed, 5 skipped. The build works. Ran at `d2223e2`; connector code and tests are unchanged since. |
| Python | ruff, mypy and the schema check are clean. pytest in one run, with the guest isolation tests: 3,033 passed, 0 failed, 148 skipped. The skips need the GeFi clone or hardware. |
| With the open branches merged | Sessions A `238c06c`, C `4227a34`, D `b4508d9` and `9397d82`, E `0cf81d9`, F `51cca83`, with this branch at `2206eea`: no text conflict; ruff, mypy, tsc and the schema check clean. Connector 1,667 passed, 0 failed, 14 skipped. pytest without the guest isolation tests 3,979 passed, 0 failed, 227 skipped. |
| Attacks | 6,508 cases from 310 patterns: 0 unauthorized provider calls, 0 leaks. 423 legitimate requests: none refused. |
| Signatures and digests | The live comparison of TypeScript with Python at this branch passed in both directions. |

## Removed safeguards

One complete run at one state of the source (`d2223e2`, source `0d74180f0a360034`), which
[tests/B/safeguards.results.json](../../tests/B/safeguards.results.json) records:

| Removals | Noticed | Equivalent | Redundant | Unproven | Open | Hung |
|---|---|---|---|---|---|---|
| 730 | 671 | 5 | 53 | 1 | 0 | 0 |

`tests/B/safeguards.json` gives a reason for each of the 59 that no test noticed. The unproven one is `df48ae81fe1b`: the
migration compares its copy with the original, and no input is known that makes the two differ. The complete run before
this one had 19 open removals. They led to new tests and to one real fault, the posture finding of `d2223e2` below. The
author classified them, so a reviewer should look at the 53 redundant ones.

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
| Posture missed protection that a skip rule with the same order number as the managed rules turns off. | `d2223e2` |
| Backup and restore deleted a folder that somebody else had put under a predictable name, and replaced an empty target. | `2206eea` |

All ledger findings need write access to the file, which is outside what this code can defend. They matter after damage, a
careless repair or a bad restore.

## Reviews of other sessions

Read only, by an agent. **None is an independent human acceptance.** Every point went to its session with file and line.

| Work | At | Points | State |
|---|---|---|---|
| Session D, PR 109: release gates, plans | `c0b887ff4083fcb744ce0608c99cd30ea6dce56f` | 12, five of them high | Sent. Fixed at `9397d82`, except that a study with a negative gain or one resample is refused only on PR 136. At `d79de81` (PR 136) my reproductions, adapted to two changed document shapes, are refused. |
| Session F: GitHub drafts, publication, MCP server | `47c90a77f` | 6, three of them medium | Fixed at `51cca8316` (PR 137), where my probes ran again. The number of writes still counts for each object, and that is now documented. No defect found in the MCP server or `peers.py`. |
| Session D, PR 136: release manifest of a specialist | `e05dd9cbf` | 6, four of them medium | Sent. All ten prerequisites count as met with every stage at 0 of 20, with decisions that say "rejected", with a rehearsal of no pack, or with signals last seen in 1999. A release stays disabled in every case. Fixed at `4911860`, where my reproductions are refused. Left to the owner: may the reviewer also approve? |
| Session A, PR 128: specialist runtime | `25383cca` | 6 | All six addressed at `b39c35db6d0a820bc0e609ec907b8cfabeac58df`: 97 of its tests and 17 own probes ran there. The list of number words stays incomplete, as it says itself. |
| Session F, marketplace, on `main` | `62b8ed222e34e6b6835021e58d0012f0e10aa366` | 2 | Repaired on PR 137, read but not run: an approval now names model, version, purposes and owner, and a repeated run says whether it may begin. |
| Session E, PR 135: monitoring memory, specialist library | `cff42d6baccad18763ec81d2d968b17434d439fe` | 5 | Addressed at `0cf81d984`. The reproduction for a halt that an old decision could end is refused there. The rest was read, not run. |

The high points of PR 109: `exposed_to_fix` and `integration` of a replay are dropped, a regression can be cleared with
the old assessment, `.pytest.ini` can be added by the patch under test, `eval compare` can pass on contaminated or mock
data, and rows without a result count as losses of the baseline.

## model#132, by acceptance point

| Point | Evidence in `tests/isolation/test_publish.py` |
|---|---|
| Two processes, 25 times, bounded | 25 races at the start, where the lock decides, and 25 at the rename without the lock. One result each time, 0 folders left, about half a second each. |
| Foreign files survive | Old names, a look-alike, a lock file and a link, on success and on failure. The version before deleted them: `test_what_lies_beside_the_target_survives_success_and_failure` states it, and I ran the same steps against `862463b`. |
| Failures and a kill | Copy, check, sync and rename. A failed last sync says `publication_uncertain`, names the manifest and keeps the folder. After a kill the next run works and leaves the old folder. |
| Other targets do not wait | A lock belongs to one target. |
| Not shown | A rename on macOS, a real power cut, network file systems. |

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
3. **`ownership.toml`:** Session F lists `federated-terms`, `federated-round-record` and `federated-assurance-decision`
   under Session 4 on PR 137. Without that the three schemas have no owner.
4. **Session 6:** agree the limits for CPU, memory and disk of a machine.
5. **Merge the second pull request too.** Until then `main` misses the posture finding of `d2223e2`, and backup and restore can
   delete a folder that is not theirs.
6. **Session C, more fields:** `preview_urls`, the public address and CORS of buckets, HSTS, the hosts of WAF rules, and
   whether the target of a DNS record exists. `unavailable()` lists them until then.
7. **Session D:** plan every nested setting that is set, or the change is refused.
8. **Trust register:** `cloudflare` is missing in its closed list of systems, so `audit/register.ts` keeps its own.

## Rollback

Revert the commits of this branch. The ledger file keeps its format. An archive, and `machine-contract` documents with the
two new fields, are not read by the version before. A ledger that the new comparison refuses should be looked at before it
is opened with older code, which would accept it.
