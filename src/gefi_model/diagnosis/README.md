# Regression investigation (#23)

Given a failing test, a commit where it passed and a commit where it fails, this ranks the changes that could be the
cause, gives reasons for and against each, and tries to refute them by replay. It ends in one of three ways:

- `confirmed`: a causal replay, its controls and their repeats were all seen.
- `hypotheses`: ranked suspects and the one replay that would tell most next. Nothing is claimed.
- `abstained`: with a reason code.

```bash
# Both commits indexed first, see ../adapters/repo/README.md. Ranks only: this command never runs a test.
uv run gefi-model investigate test_steps.StepTests.test_send --test-path platform/ci/tests/test_steps.py \
  --bad <full sha> --good <full sha> --message "AssertionError: ..."
```

Without `--good`, `--lane` and `--check` look it up in imported CI evidence: the nearest ancestor whose verified record
passed. A commit that both passed and failed is not used. An unverified record is not used.

## What a confirmed cause needs

| Replay on the failing commit | Must | Otherwise |
|---|---|---|
| nothing reverted | fail | `not_reproduced` |
| everything reverted | pass (if the test file changed: everything but the test) | `good_commit_does_not_pass` |
| one candidate reverted | pass | that candidate is `refuted` |
| the first and the third again | give the same results | `nondeterministic` |

Candidates are tried one at a time in ranked order, at most five. If none is enough, sets are halved until the smallest
one that is found remains, so two faults behind one failure are reported together. All of it shares one budget (12
replays by default). When the budget ends, the result is `hypotheses`. The contract itself rejects a confirmed cause
without these replays.

"Confirmed" means: with this change reverted, this test passes. It does not say that the change was a mistake, or that
no other change would also turn the test green. A changed test can be the cause.

Other abstentions: `base_unavailable` (no good commit, or not in the clone), `nothing_changed`,
`index_of_another_commit`.

## A task for an engineer

`investigate --proposal` prints a task instead (`gefi.model.task-proposal.draft`). It has one of three levels:

| Level | Means | Next step |
|---|---|---|
| `symptom_only` | The failing tool reported it, and no change can be named. The status is `needs_evidence`. | `find_evidence` |
| `likely_cause` | The failing test reaches the change | `replay`, with the steps, before anybody repairs |
| `reproduced_cause` | Reverting it made the test pass, with controls and repeats | `repair`, or `find_evidence` if the replays were simulated |

Each place is cited by commit, path, lines and blob. A deleted file is cited at the good commit. Tests that reach the
changed code are listed with the number that was left out. The task states what is unknown, and what would show that it is
done. It runs nothing and opens no issue.

## Ranking

A candidate is one changed file, or files that cannot be reverted alone: both sides of a rename, and a file that was
added or deleted with its changed importers. Evidence, strongest first: the failing test reaches a changed function
(nearer is stronger), reached code names a changed data file, the test itself changed, a loaded file names it, the file
is only loaded. The message naming it adds to that, as do a lesson and an earlier cause with the same fingerprint. A
file with no known path from the test is listed last, with that stated against it.

Lessons come through the `KnowledgeStore` port as `gefi.model.lesson.v1` documents. One that was learned after the
failure, was not valid then, or has other bytes than its reference is left out and named. Before a result is returned
the store is asked again, and a lesson that has been withdrawn leaves the ranking. A lesson only moves a candidate up.
Text that addresses an agent is removed from the failure message.

## Replays

`PortReplayer` sends each counterfactual as a reverse patch in a `run-tests` request to an `Executor`. This package
starts no process. `tests/repo/local_executor.py` implements the port for the synthetic cases and for GeFi's reviewed
history. It is **not** a sandbox, and its results carry `integration: mock`.

Not yet possible with the isolated executor on Session 4's branch, read at `2d583e6`: it refuses an empty patch
(`candidate_empty`), which is the unchanged control, and a patch that deletes a file (`patch_unsupported`), which
reverts an addition. Until that changes, an investigation through it returns `hypotheses`.

## Measured

Same replay budget (12) for each ranking, 24 December 2026, four shared cores, index already built.

**Synthetic, 24 cases** (`python -m repo.compare_diagnosis 12 60` from `tests/`), at least 60 unrelated changed files,
pinned upstream indexer. 20 have a cause and 4 must be refused.

| Ranking | Top 1 | Top 3 | Confirmed | False causes | Refused | Replays, all cases | Median time to confirmed cause | Time, all cases |
|---|---|---|---|---|---|---|---|---|
| fingerprint only | 1/20 | 1/20 | 17/20 | 0 | 4/4 | 226 | 1.3 s | 27 s |
| code graph | 19/20 | 20/20 | 20/20 | 0 | 4/4 | 119 | 0.7 s | 16 s |
| graph and lessons | 19/20 | 20/20 | 20/20 | 0 | 4/4 | 120 | 0.6 s | 14 s |

**GeFi history, 12 cases** (`python -m repo.history_cases SCRATCH 24 10 12`). Improvements under `platform/ci` of the
pinned base are reversed, together with the nine commits before them, giving 2 to 35 candidates. Of 24 commits tried, 8
had no test that tells the two sides apart and 4 had no single cause. The ranking was written on the synthetic cases
and not changed between this run and this report.

| Ranking | Top 1 | Top 3 | Confirmed | False causes | Replays, all cases | Median time to confirmed cause | Time, all cases |
|---|---|---|---|---|---|---|---|
| fingerprint only | 1/12 | 1/12 | 12/12 | 0 | 98 | 1.6 s | 24 s |
| code graph | 10/12 | 11/12 | 12/12 | 0 | 63 | 1.3 s | 17 s |

How to read this:

- A fingerprint alone usually has no earlier cause to point to, and then makes no guess. It gets better with more
  history than these sets hold. In the synthetic set its one wrong guess is the case built to mislead it.
- Lessons showed no gain here: the graph already ranks these causes first, and one misleading lesson cost a replay.
- Historical causes were labelled by reverting every candidate alone, which is the same operation that confirms one. The
  confirmed column is therefore partly circular. Top 1 and top 3 are not.
- These are small Python tests that run in under a second or a few. Times exclude indexing (about a minute per full
  GeFi commit) and say nothing about database, browser or Rust failures.
- The synthetic cases were written by the author of the ranking.

## Not run

- Adjudication by a person. Session 5, an AI session, confirmed the 24 synthetic labels by reverting files with its own
  code. Nobody else has checked the historical causes.
- A real incident from a CI artifact, a TypeScript, Rust or SQL replay, and any replay in the isolated executor.
- Any real repair lesson: none is admitted yet. Session 3's library at `2d75876` was asked once by hand, in a temporary
  merge, and its synthetic lesson was read correctly. The tests here serve invented documents of the same contract.
