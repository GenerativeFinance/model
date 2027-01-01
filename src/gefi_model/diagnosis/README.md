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

A candidate is one changed file, or files that cannot be reverted alone, such as both sides of a rename or a changed
importer and an added or deleted file. Ranking starts at the unique indexed test definition. A resolved call from that
definition supplies stronger evidence than a lexical reference, and an indexed file reference is stronger than an
unresolved filename. File-level imports remain lower-confidence leads when a test identity is missing or ambiguous.
The failure message can record a competing clue. A name in it supplies no graph weight. Lessons and confirmed earlier
causes with the same fingerprint can still move a candidate up. The comparison stops when a provided index identifies
another commit. Confirmation still requires the failing, passing and counterfactual controls and their repeats.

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

### Mixed-language engineering cases

```bash
PYTHONPATH=tests uv run python -m repo.bench_engineering --distractors 80 --repeats 5
```

The five synthetic cases cover a Python financial calculation, a TypeScript API, a Rust service contract, a Worker
configuration and a cross-language schema reference. Each compares the same two immutable trees. The newest commit
changes 80 unrelated files and also changes same-named or nearby code. The comparison used main at
`699019d6e04992da2be629201796fd5bb1ca2e40` and the candidate on the same host. Each row samples 25 rankings with the
indexes already built. Context size is the mean serialized size of the first three hypotheses.

| Ranking | Expected path first | In top three | p50 | p95 | Mean top-three context |
|---|---:|---:|---:|---:|---:|
| Main | 2/5 | 5/5 | 183 ms | 380 ms | 900 bytes |
| Scoped evidence | 5/5 | 5/5 | 163 ms | 240 ms | 971 bytes |

The scoped lookup found the requested definition behind 80 global matches. The runway impact result retained the
expected test and removed a same-named unrelated test. The CI case recovered the named test after receiving a frame from
another file. Its serialized explanation increased from 2,604 to 2,937 bytes with the citation and discrepancy recorded.
These are author-written synthetic cases. The timing advantage varied with contention. During the sharded full suite,
the corresponding p50 was 441 ms on main and 517 ms on the candidate. The fixture ranks qualify no runtime or causal
diagnosis.

The same command accepts `--product-repo PATH --compare-revision FULL_SHA` for a read-only public source check. It
reports verified locators, missing dependants, context size, latency and the original runway introduction from Git.
Each result uses the unchanged product lock. The comparison to a newer revision only reports which checked paths have
changed.

At the locked GeFi revision `a81d26931d59006789e1157a0260df00c39da205`, the public probe indexed 11,596 files in
188 seconds while the full test suite was running. All five expected dependency paths were present. Query times ranged
from 120 ms to 3.52 seconds and the three highest-ranked impact entries occupied 747–886 JSON bytes per query.

- The Python and TypeScript tests read the same runway fixture. The Python test also imports the runway producer.
  [Python reader](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/tests/test_runway.py#L7-L10) · [TypeScript reader](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/packages/calc/src/runway.test.ts#L5-L6)
- The project-finance result reader resolves to the TypeScript API and its test. The Worker probe resolves its pinned declaration.
  [API source](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/apps/api/src/model-results/project-finance-schedule-readback.ts#L80) · [Worker declaration](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/workers/api/wrangler.jsonc#L12-L17)
- The pinned Rust graph identified the crate and left the wildcard binding empty. Symbol impact now lists its
  conformance test as a likely dependant of `validate`.
  [Rust conformance](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/packages/service-contracts/tests/conformance.rs#L1-L10)

The runway producer entered the product tree in `73c88d32ca07ae02781025a3e74059feef48b81f` after
`2b5676e39506bdcbddedf26dc79450622fdbec73`. The five probed source paths had identical blobs on product main at
`1b134dd59f1398e8264b7fb51e5cb3c15a38a809`. These observations come from Git and the static index.
[Runway producer](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/quant-engine/gefi_quant/runway.py#L11)

### Existing replay measurements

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
