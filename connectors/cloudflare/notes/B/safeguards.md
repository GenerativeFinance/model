# Removed safeguards: how to run, read and repeat

`tests/B/safeguards.ts` takes one refusal at a time out of a copy of session B's code and expects the tests to notice.
It works offline with synthetic data (`integration: mock`). A complete report shows what the tests notice. It is not the
independent acceptance of #63 or #64, and says so itself (`independent_review: not_run`).

## A complete run

In `connectors/cloudflare`, after `npm ci --ignore-scripts`, with everything committed:

```bash
node tests/B/safeguards.ts --jobs 4
```

It can be stopped at any time. The same command goes on. When it ends, this writes `tests/B/safeguards.results.json`:

```bash
node tests/B/safeguards.ts --report
```

| Option | What |
|---|---|
| `--list` | Every removal, read from the code. |
| `--id X`, `--only policy/ledger.ts`, `--pairs` | A part. A pair always comes with its members. |
| `--shard 1/4` | For several processes. A pair and its members are in the same shard. Shards of one machine share the results. |
| `--minutes 30` | Starts nothing new after that time. |
| `--state FOLDER` | Keeps results somewhere else, for a repetition from nothing. Give the same folder to `--report`. |

Exit code 0: all noticed or explained. 1: something is open or has no answer. 2: refused, with a code.

## What is kept

In `.gefi-model/safeguards/<candidate>/`, which Git ignores. The candidate is a digest of all source and test files,
`package-lock.json` and the Node.js version. Markdown files, `notes/` and the explanations are not part of it.

- `manifest.json`: checks in order, digests of source, tests and lock, runtime, commit and tree.
- `checks/ID.json`: one result, written whole or not at all, with a digest of itself.
- `runs/ID.json`: time, highest sampled memory, and how much time the reused results saved.

| Outcome | Means | On the next run |
|---|---|---|
| `noticed` | A test failed. Its name and a sanitized reason are kept. The run stops at the first one. | Kept |
| `quiet` | All tests passed. It needs an explanation or a test. | Kept |
| `hung` | A test or a group of tests did not end, twice. | Tried again |
| `crashed` | A process died or the machine lacked something, twice. | Tried again |

Planned is executed plus unavailable. Executed is detected plus explained plus unresolved. `hung`, `crashed` and
`not_run` are unavailable. An `unproven` entry is unresolved, although it has a reason.

## When it refuses

| Code | What to do |
|---|---|
| `baseline_noticed`, `baseline_hung`, `baseline_crashed` | The tests fail with every safeguard in place. Repair that first. Nothing was tried. |
| `conflicting_results` | Two processes had different answers. The tests are not steady: find out why, then delete both files. |
| `mixed_candidates`, `wrong_revision`, `not_on_manifest` | Files of another revision were copied here. Delete the folder of this candidate. |
| `source_changed` | Somebody edited the source. Results so far belong to the state before. |
| `partial_selection` | `--report` is about all removals. Leave out `--id`, `--only`, `--pairs` and `--shard`. |
| `bad_option`, `nothing_chosen` | Correct the options. |
| `missing_results`, `incomplete_pairs`, `damaged_results`, `no_baseline`, `no_manifest`, `other_manifest` | Run again without `--report`. |
| `stale_explanations` | Correct `tests/B/safeguards.json`: the removal is gone, or a test notices it now. |

## Repeat one result

Check out the `commit` of the report, take an id from `failures`, `quiet` or `follow_ups`, and begin from nothing:

```bash
node tests/B/safeguards.ts --id 39967806cea4 --state /tmp/replay --jobs 1
```

This is what came out at one candidate, stopped with `kill -9` after the first result and started again:

```text
candidate 5feaf12f3c641140 (retry): 3 checks, 1 of them done before
module                         planned    executed    detected   explained  unresolved unavailable
policy/ledger.ts                     3           3           2           1           0           0
```

Alone, the removal was `quiet`. Together with `8c24df6c9301`, the control behind it, it was `noticed`:

```text
ledger.test.ts > every field that ties a plan and its approval to the request counts by itself
ERR_ASSERTION: Expected values to be strictly equal: + actual - expected + undefined - 'approval_required'
```

The first run took 128 s, 57 s of them for the baseline. The second took 52 s and did not repeat 72 s of work. The most
memory in use was 1.1 GiB with one job. After `kill -9`, delete `gefi-safeguards-*` in the temporary folder. Ctrl-C and
`kill` clean up by themselves.

For a reviewer: `follow_ups` names every case that is open, unproven or without an answer, and `explained_in_words_only`
those that no pair shows. While a pair is incomplete, its first member is listed as NOT NOTICED. The `--id` of a pair is its first member.
