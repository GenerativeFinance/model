# Provenance of a receipt

Issue [#187](https://github.com/GenerativeFinance/model/issues/187). Code: `src/gefi_model/evaluation/provenance.py`.
No person has accepted this procedure yet, and no receipt of a real model exists.

## Why

Before, `receipts.verify` recomputed the arithmetic and nothing else, and an assessment relied on its caller to run it
first. A wrong scan for exposure, another evaluator program or an invented registration did not show. A digest is no
proof: whoever makes up a score can compute the digest that fits.

## The four states

| State | Meaning | Can be assessed |
|---|---|---|
| `verified` | Everything that can be recomputed came out the same | yes |
| `unverified` | Nothing contradicts it, but something was not handed over. `missing` names it | no |
| `refused` | Something contradicts it. `findings` names it, never a task | no |
| `legacy` | `eval-receipt.v1`. It names no registration. Its arithmetic can still be read | no |

`verified` does not mean true. `open` lists what no computation here can show: that each observation happened, who the
evaluator is, what the host was, whether a model saw a public fix in training, and an independent review.

## What is worked out again

| Bound | How |
|---|---|
| Plan, subject, owner, evaluator, split, seed, scoring rule | Fixed in a registration before the run, compared with the receipt |
| Model and prompt revision | Part of the subject. A subject that uses a model has to name both |
| Evaluator program | Digest of the source that runs now |
| Tasks and answers | Digest of all cases, or a keyed commitment for a protected set |
| Documents of the arm | Digest of the corpus |
| Each scan for exposure | Made again from the task, the answer and the documents |
| Outcomes and score | Digest and full recomputation against the frozen public rubric and the protected expectations from the checker |
| Protected expectations and run facts | The run registration names a domain-separated keyed commitment to the abstention map and a digest of the declared code and environment |
| Custody | See below |
| Time | registered <= started <= finished <= issued <= now < expires. `now` never comes from the bundle, see below |

An `assessment` runs this check itself. A caller cannot forget it or pass an old result. It also stays blocked until

- the split is protected, the run is integrated and complete, and no task was exposed or left without a scan
- no slot of the plan is blocked
- a person accepted `levels.json` before the run started, and that decision can be authenticated.

`status` counts an assessment only when `reassess` works it out again from its evidence. One that cannot be worked out
again raises nothing. If it is newer and claims less than the current one, it stops the subject: the state is
`suspended` with `unverified_assessment_supports_less`, until an assessment of a new receipt is verified or somebody
revokes the weaker one. So anybody who can write the history can stop a subject, and nobody can raise one that way. A decision names its day, and
it holds only for the newest assessment, from the day that this was issued.

## What a bundle may not say about itself

A bundle is written by whoever wants it to pass. These come from the person who checks, and the result lists in
`left_aside` what a bundle brought anyway:

| Name | Where it comes from |
|---|---|
| `now` | The clock of this host. `--at` replays an earlier check, and `clock` then says `given_by_the_caller` |
| `custody`, `opened_before` | `--custody file.json`: `{"book": <as below>, "opened_before": [<case sets>]}` from your own reading of the book |
| `custody_head` | `--custody-head`, from an independent note of the book's current verified head |
| `case_key` | `--key` |
| `canaries` | `--canaries`, a JSON list, including an explicit empty list when the custodian used none |
| `abstentions` | `--abstentions`, the private slot-to-Boolean map used in the protected registration |

The protected verifier requires these independent inputs. Use private files outside every Git checkout. Older
protected registrations lack the keyed expectations and run-facts bindings. Use the original evaluator for
historical replay. Register and score again to obtain an assessable receipt under the current verifier. Keep the custody snapshot separate from the evaluator's bundle.
The verifier compares the supplied snapshot head with the independent note. It relies on the custodian to verify
the original book and authenticate the people who recorded its entries.

A human decision supports a level up to the expiration of the assessment it actually accepted. New evidence may
lower that level before then. Keeping later evidence current requires a decision for that evidence before it can
extend an earlier approval.

## For Session F: custody

The custodian's book, its entries and its order stay with `gefi_model.science` ([pull request
178](https://github.com/GenerativeFinance/model/pull/178)). There is no second book here. The check takes the result of
your `read_book` as plain data:

```text
custody = {"head": <digest of the last entry>, "problems": [...], "set": <the Uses of this set>}
```

| Field of `Uses` | Has to be |
|---|---|
| `holdout` | `provenance.case_set(cases, key)`, which is HMAC-SHA256 as in your `commitment` |
| `model` | `subject_digest` of the receipt |
| `plan` | `plan_digest` of the receipt |
| `released_to.id` | `evaluator` of the receipt |
| `state` | `scored`. While it is `released`, the entry of the scoring is missing |
| `run` | `receipt_digest` |

Please confirm this mapping, above all that `run` is the digest of this receipt. Until then it is a proposal.

## For Sessions E and F: examples

```bash
uv run gefi-model eval provenance --examples
```

This prints a synthetic bundle that verifies, and 18 changes of it. Each change has a digest that fits, and each is
refused, unverified or legacy. The run is a mock. `uv run gefi-model eval provenance bundle.json` checks a bundle of
the same form. Pin the revision of this repository: a receipt names the digest of the evaluator program, so it verifies
only with the same program.

## Cost

One process of a shared container with 4 cores, Python 3.12, synthetic outcomes, 100 documents of 300 words,
2026-12-28. Three runs each.

| Outcomes | Scans | Task-document comparisons | Whole check | Arithmetic alone | Extra memory at the peak |
|---|---|---|---|---|---|
| 1,000 | 1,000 | 100,000 | 0.36 s | 0.13 s | 8 MiB |
| 10,000 | 10,000 | 1,000,000 | 3.0 to 3.7 s | 1.5 s | 21 MiB |

Two things made this possible, and neither changes a result:

- Each document is read once for all tasks. A test compares the reports with those of a list.
- The exact confidence interval used a sum that grew with the cube of the tasks. Now each term has a lower and an upper
  bound, and the exact sum decides only where the bounds cannot. On 2,000 random cases and 2,000 limits placed exactly
  at or just below a tail value, both agree. Before, the arithmetic alone took 1.2 s for 1,000 outcomes and was
  stopped unfinished after 50 s for 10,000.

## To go back

Revert the commit. Receipts of the second version are then unknown to the old code. None exists outside tests.

## Follow-up verification benchmark

Run on generated development cases with 100 synthetic corpus documents and no provider access.

```bash
PYTHONPATH=tests uv run python -m evaluation.benchmark_integrity provenance 1000 10000
PYTHONPATH=tests uv run python -m evaluation.benchmark_integrity arms 1000 10000
```

| Cases | Provenance replay on main / follow-up | Three-arm comparison on main / follow-up |
|---:|---:|---:|
| 1,000 | 0.234 / 0.207 s | 3.904 / 3.150 s |
| 10,000 | 3.062 / 3.777 s | 29.251 / 21.585 s |

These single samples use model main `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` and the follow-up on a shared
Linux runner. Main and the follow-up returned identical arithmetic scores, arm summaries and paired readings.
The provenance replay repeated one scan per case. At 10,000 cases it reported 8,500 accepted, 1,000 failed oracles
and 500 missing, with an exact 95% acceptance interval of 84.28–85.70%. Cost per accepted task was unavailable
because usage was incomplete. The three-arm benchmark added 10.82 MiB peak RSS after the synthetic inputs were
built. All inputs and usage in both measurements are mock.
