# Lessons from verified repairs

Issue [#21](https://github.com/GenerativeFinance/model/issues/21). Code: `src/gefi_model/experience`. Product pin
`a81d26931d59006789e1157a0260df00c39da205`.

A lesson records why something failed and which repair worked. It is served only when the repair was reproduced, its
cause was tested, and an uninvolved person approved it. A merged pull request, a green CI run or a convincing
explanation is not enough.

## State

The library holds no real lesson. All tests use synthetic incidents, and every synthetic lesson reports
`integration: mock`. The first real one needs a repair from issue #14 with a replay from issue #15, and rights decisions
for its sources.

## From repair to lesson

| Step | Who | What is required | Refusal |
|---|---|---|---|
| Propose | Producer | The product's `repair-receipt.v1`, matching the lesson's revisions, test and cause | `receipt_mismatch` |
| Rerun | Verifier | The regression test passes at the fixing revision, run by someone uninvolved | `rerun_missing` |
| Probe | Verifier | With the repair in place, putting back only the stated cause makes the test fail again | `cause_unverified` |
| Decide | Reviewer | All of the above, current rights, and no dispute | see below |

"Uninvolved" means not the author of the repair or the lesson, not its reviewer, and not whoever ran the earlier tests.
Names are compared without case. Callers must authenticate people; this code does not.

The probe is what catches a false cause. If the test still passes with the stated cause put back, the lesson is withdrawn.

## Receipts

`experience/receipts.py` reads the product's `regression-replay.v1` and `repair-receipt.v1` at the pinned commit. It
computes digests and states again instead of trusting them. `from_model_receipts` turns this repository's
`ExecutionReceipt` and `ReviewReceipt` into the same form. The result is a mock if any part of the evidence is.
Pass that result to `propose` as `integration`. A lesson that claims more than its evidence is refused.
[Pinned GeFi reader](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/repair/history.py#L182)

Compare with the product's own code:

```bash
GEFI_MODEL_PRODUCT_REPO=/path/to/gefi uv run pytest tests/experience -m requires_gefi
```

CI skips this comparison, because it has no clone of the product.

## When a lesson applies

The caller passes the digest of each symbol and the version of each dependency at one commit.

| The code has | Result |
|---|---|
| The defective content everywhere, same versions | Served, `defect_present` |
| The repaired content everywhere, same versions | Served, `already_repaired` |
| A mixture | Withheld, `partly_repaired` |
| Any other content of an affected symbol | Withheld, `symbol_changed` |
| Another or an unknown dependency version | Withheld, `dependency_changed` |

Unrelated edits do not matter, because symbols are compared and not files or commits. A wrong digest in a lesson can only
make it apply less often.

Each result says why it was chosen (`why_similar`), and gives a counterexample: a similar symptom for which the lesson is
wrong. Withheld lessons are counted by their first reason, not shown. The code is compared first, so a withdrawn lesson
about other code counts as `symbol_absent`. Every lesson that applies is then checked in full.

With invented lessons of which one in a hundred applies, a lookup among 1,000 took 65 ms (10.6 s when each was checked in
full) and among 5,000 it took 341 ms. Measured on 2026-12-28 with
`uv run python tests/experience/benchmark_retrieval.py 100 1000 5000`.

## What takes a lesson out

| Event | Effect |
|---|---|
| A later rerun fails, or a probe refutes the cause | Withdrawn at once |
| Any receipt, fixture, environment, merge or cause record is revoked, including those of the rerun, the probe and a failed approach | Every lesson that rests on it is withdrawn |
| A source is changed, expired, unavailable or revoked, or a right is lost | Withheld |
| Two causes for one failure both pass a probe | Both withheld until one is withdrawn, `cause_disputed` |
| A failed repair is recorded for the same fix | Withheld, `fix_contested` |
| The incident family or its evidence becomes protected evaluation material | Withheld |
| Reviewer policy or rights decisions changed | Withheld until reviewed again |

A withdrawn lesson cannot return; a corrected one gets a new ID. Whatever stops a lesson also stops the caches,
notes, datasets and models registered with it as parent, including expiry. The research store asks the library each time,
and refuses lessons when no library is open. The audit trail keeps its digest, the reason and the time.

Failed repairs are kept apart. Only a reviewer can list them, always with the status `unsuccessful_repair`.

## Documentation proposals

`propose_note` drafts a cited note when two or more different incidents have the same cause. Its state is `proposal`,
and it changes nothing by itself. When any of its lessons stops being usable, the note is `stale` and its text is withheld.

## Duplicates, regressions and training text

- `similar` finds lessons with the same change or nearly the same reasoning. A reviewer has to pass `similar_digest` to
  `decide`, which shows that they saw them.
- A lesson that was rejected cannot come back with the same content under another ID.
- `record_regression` links comparable later test runs to a lesson. Both the verifier and the test executor must be
  independent of the original repair and lesson. A failed run says that the defect is back and blocks improvement
  proposals based on that lesson. The original lesson remains evidence about its own two revisions.
- `adaptation/data.py` takes text for training only when `statements` finds it word for word in a usable lesson. Rejected
  lessons and failed repairs are refused, also as near copies.

## Review checklist

1. Does the probe patch put back the stated cause and nothing else? Read the patch with the recorded digest.
2. Would the counterexample really mislead someone, and does the lesson rule it out?
3. Is the family right? Variants of one incident must share it, or they could end up on both sides of an evaluation.
4. Does `exposed_to_fix` say whether the repairer could have seen the reference fix?
5. Is any text confidential, or copied from a source without the right to reuse it?

## Limits

- `revoke_when` lists conditions that a person must watch. The code does not evaluate them.
- Only a reproduced failure with one named test fits. Incidents without a regression test cannot become lessons.
- One rerun and one probe do not rule out a flaky test. Repeat them when timing is involved.
- The causes are the product's six categories.

## Undo

Call `withdraw` for one lesson. To remove the module, delete `experience.db` and revert the pull request. `research.db`
keeps a tombstone for each withdrawn lesson.
