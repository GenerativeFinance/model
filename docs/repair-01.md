# First supervised repair

Issue #14. The runway form in `GenerativeFinance/gefi` read a growth rate typed as `2,5` as 25 percent. This pilot takes
that historical defect from a verified failing commit to a review packet that waits for a person.

**The loop runs, but nothing is qualified.** No model wrote the patch, its author had seen the product's fix, the
replay belongs to the same session, and no person has accepted the candidate.

## The pair

| | Commit |
|---|---|
| Failing | `4a7e14802f5c04113ff79eb0e55de62fc6fdaa50` |
| Fixing (its child) | `d124618df10a87d877117f3bab369952c1ee447d` |

`pilot verify` checks this each time, against exact test digests and names:

| Tests | Failing commit | Fixing commit |
|---|---|---|
| 5 existing product tests | Pass | Replaced by the 7 below |
| 4 pilot tests, written from [`issue.md`](../pilots/repair-01/issue.md) | 1 to 3 fail by assertion. 4 guards unrelated behaviour and passes | Pass |
| 7 product tests from the fixing commit | 6 and 7 fail by assertion | Pass |

## Run it

You need a clone of the product, Node 22.18 or later, and Linux with unprivileged user namespaces.
Put this in `gefi-model.toml`, which is your local file:

```toml
product_repo = "/path/to/gefi"
operators = ["your-name"]
```

Check the pair and prepare the plan:

```bash
uv run gefi-model pilot verify
```

```bash
uv run gefi-model pilot prepare --operator your-name
```

Authorize that exact plan. The two digests are in the output of `prepare`:

```bash
uv run gefi-model task authorize repair-01 --operator your-name --plan-digest PLAN --manifest-digest MANIFEST
```

Run the candidate, which stops at the packet:

```bash
uv run gefi-model pilot execute --out repair-01-packet
```

Read `summary.md` and `candidate.patch`, then decide. Use `reject` to refuse it:

```bash
uv run gefi-model task decide repair-01 accept --operator your-name --packet-digest PACKET --base-sha 4a7e14802f5c04113ff79eb0e55de62fc6fdaa50 --reason "Why"
```

Accepting records a decision and does nothing else. There is no command that pushes, comments or merges. To withdraw,
run `task cancel` or delete the local state directory. The product clone is only read.

## Observed

[`run-record.json`](../pilots/repair-01/run-record.json) holds the digests of one run on 2026-12-24. All 9 required tests
passed in the writer's run and again in the replay, and the task stopped at `awaiting_human`. The session started that
run and entered the authorization itself under a placeholder name. That tested the mechanism. It was not a person's
authorization.

The candidate was also run against the product's own later test, for the reader's information. It passes 5 of 7:

- Test 6 expects certain words in the error message. The candidate leaves the shared message as it is.
- Test 7 refuses `2.5 %`, with a space before the sign. The candidate reads it as 2.5 percent, as the shared parser did.

Whoever decides should say whether `2.5 %` ought to be refused. The issue text did not settle it.

## Refusals

These run in CI on a synthetic repository with real Git and Node:

| Case | Result |
|---|---|
| Candidate with no change | Refused before testing |
| Comment only, wrong fix, broken unrelated behaviour, syntax error | Attempt fails. After two, the task fails |
| Candidate that exits before its tests run | Counts as not run |
| Patch to a test or to another file | Refused |
| Frozen test changed on disk | Refused |
| Pair whose base lacks the defect | Refused |
| Base changed | Decision refused, task superseded |
| Writer reviews itself | Refused |
| Changed byte, or approval of an earlier packet | Needs a new packet and a new decision |

The early exit was a real hole found by these tests: Node reports such a file as one passed test. The runner now also
checks the names of the tests.

## Isolation

Tests run in new Linux namespaces with no network and with `/home`, `/root`, `/tmp` and `/run` hidden. A probe checks this
before every session, and the pilot refuses to run without it. It is a stopgap for the executor of #13: the kernel is
shared, system directories stay readable and memory is not limited. The code under test shares a process with its
tests, so hostile code could forge a result. Receipts say `enforced: false`.

## What blocks qualification

| Blocker | Needs |
|---|---|
| No model took part | An approved local model (#10) |
| `exposed_to_fix: true` | A different defect, whose fix the writer cannot see |
| Isolation not qualified | The executor of #13 |
| Replay by the same session | The evaluator of #6, with its own custodian for the tests |
| Plan from a template | The planner of #11 |
| No authorization or decision by a person | A named reviewer, with authentication |
