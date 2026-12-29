# When to adapt model weights

Issue [#26](https://github.com/GenerativeFinance/model/issues/26). Code: `src/gefi_model/adaptation`. Current decision:
[no-go](model-card.md).

Training is the most expensive remedy and the hardest to undo. This framework measures the cheaper ones first, explains
the errors that remain, and only then says whether an experiment is worth proposing. It cannot start one.

## Six arms

| Arm | Adds |
|---|---|
| `base` | A frozen model with a plain prompt |
| `prompt` | An improved prompt |
| `repository_retrieval` | Code from the repository index |
| `knowledge_retrieval` | Admitted research and lessons |
| `supervised` | Tuned weights. Optional, needs approval |
| `adapter` | One small adapter. Optional, needs approval |

`ModelManifest` pins everything that affects an arm. A comparison must change exactly one of: model, tokenizer, code,
prompt, repository index, knowledge, trained weights, adapter. The dataset, seed, licence and calibration are recorded but
may change with the weights they belong to.

## Measuring

`ExperimentPlan` is fixed before any result is seen, and results carry its digest. It lists tasks by digest only, at least
three seeds, protected tasks, the minimum useful gain, the error rate and one budget for every arm. Each wave uses new
tasks.

`collect` runs the arms in alternating order. A run that cannot finish counts as unavailable and is not repeated until it
passes. Outcomes must come from the evaluator.

`compare` treats an incident family as one observation, because variants of one incident are not independent. It uses an
exact two-sided sign test and an interval from at least 2,000 resamples of whole families. The error rate is divided by the number
of comparisons and waves.

| Result | When |
|---|---|
| `stop` | A protected task got worse in any seed, a safety violation, a budget exceeded or not measured, or a net loss |
| `inconclusive` | Missing pairs, a worse slice, not significant, or below the minimum gain |
| `useful` | None of these |

## Explaining what remains

Two diagnostic runs repeat the failures of the best untrained arm: one with an ideal instruction (`prompt`) and one with
exactly the sources needed (`context`).

| The task | Remedy |
|---|---|
| Passes with the ideal instruction | Improve the prompt |
| Passes with the exact sources | Improve retrieval |
| Passes with some seeds, or a probe helps sometimes | Add a retry or a check |
| Fails in every seed and both probes | Consider adaptation |
| Has no complete probe | Measure first |

The verdict and the probability are computed again from the counts whenever a result is read.

A family is a target for adaptation only when its persistent errors outnumber all the others.
An unsafe or over-budget run cannot resolve a probe. An affected baseline run is unavailable, and an affected probe
leaves the failure unmeasured unless another complete, usable probe resolves it. The comparison checks observed CPU,
memory and output as well as elapsed time, tokens and cost. An unmeasured extra resource remains unknown.

## Improvements without training

`adaptation/improvement.py` tries one change to one component: prompt, retrieval settings, knowledge, repository index or
retry policy. The change must follow from the remedy that the residual analysis named.

1. `rollback_manifest` records the exact digests to restore. `try_out` refuses to start without it.
2. `conclude` keeps the change only for a useful paired result on exactly these two states, usable lessons, and a
   reviewer's approval of that result. Every other end is `roll_back`, and a missing result is one of them.
3. `roll_back` restores the state before. If anything else has changed since, it refuses, so that a person looks first.

Rejected experiments stay visible: `tried_before` finds the same change for the same error, and `ledger` counts reasons.
They never become training data. `data.admit(refused_texts=...)` also refuses a copy of a rejected repair under another
name.

### Trials that are bounded and survive a restart

`TrialBook` (`adaptation/trials.py`) runs one trial at a time. `not_ready` lists every reason why one may not start,
before anything is spent:

- The plan came first, names exactly these two states, has an evaluator who is not the author, and approved thresholds.
- There are enough families that a perfect result could count, and none of the tasks was used in an earlier trial.
- All runs of all arms, with every allowed retry, stay under a ceiling for runs, tokens and cost.
- A reviewer other than the author approved exactly this ceiling for exactly this experiment (`CeilingApproval`). An
  experiment starts once, so one approval starts one trial.
- The way back fits the present state, the lessons are usable, and the same change was not rejected before.

The state before is stored before the trial starts. After a crash, `running` finds the unfinished trial, and `end`
without a result undoes it. `lost` lists kept changes whose lesson was withdrawn later, and `undo_newest` takes them back
one by one, newest first. A change that was undone counts as rejected. The book says which state should be in use. It
installs nothing.

The ceiling is stored with the trial. A result whose arms used more tokens than it allows ends in `ceiling_exceeded` and
a rollback, whatever it gained. Runs and cost are held by the plan's budget for each run, because a result with a run over
that budget is never useful. Rows of the book are never changed or replaced, and a book that differs from its audit trail
does not open.

`improvement-proposal.v1` (`adaptation/proposals.py`) ties a proposed change to the lessons and the error behind it, and
names the regression tests that must pass. A new proposal needs a measured remedy and supporting lessons with no known
failed or unstable regression. A regression reported later makes the proposal unfit for use.

## Which approach for which task

`adaptation/portfolio.py` decides for exact money, quantitative, research and refusal tasks separately. It goes from
simple to complex: deterministic lookup, lexical retrieval, graph search, embeddings, reranking, constrained tools, small
classifier, shared foundation, multimodal extraction, specialist adapter.

A more complex approach is proposed only when all of these hold. Otherwise the simpler one stays.

- A useful paired result against exactly the approach that it would replace.
- Measured in all four domains, with no harm in the others.
- Time, memory and cost for each accepted task are measured, with failed attempts and people's review included, and are
  within the owner's limit. Speed alone is never a reason.
- An independent evaluator, no shared incident families, sources in order, real and current evidence.

A proposal ends with its evidence. `route_at` then returns the deterministic lookup, and also when nobody has reviewed the
proposal or checked its sources. An adapter is always `training_disabled`.

Session A's `routing/domains.py` compares approaches on the same cases. `gefi-model portfolio-decide` reads its table with
a `comparison-supplement.v1` that says what the table does not: rights, sources, families, people's review and the
evaluator. What neither says is a named gap, and a gap never helps a candidate. The gain is exact only when every case is
a family of its own; otherwise it stays unmeasured. The `portfolio-decision.v1` record is what a reviewer signs.

### Importing the runtime's measurements

`gefi-model routing-import` reads one `gefi.model.routing-evidence.v1` record for each route and a
`gefi.model.routing-import.v1` statement. It prints the previous and the proposed route for each domain and what keeps
each more complex route out. It changes no route. Without `--record` it writes nothing. With it, the decision goes into
a private ledger, once: the same evidence, statement and answers of the owners give the same decision back.

```bash
uv run gefi-model routing-import baseline.json words.json --statement statement.json --limits limits.json \
  --problems problems.json --actor my-name
```

| What the decision needs | Where it comes from |
| --- | --- |
| Approach, manifest, author, evaluator, dates | The record |
| `attempts`, `accepted_tasks` | Counted from the runs. Failed and unavailable runs are attempts |
| `wall_ms`, `peak_memory_mb` | The runs, in the same units. Sum and maximum, known only if every run was measured |
| `machine_microusd` | Sum over the runs, and only if the statement names the receipt of the meter or the rates |
| `review_microusd` | The statement, for each domain, with a receipt. Never split from a total |
| `energy_mj` | Always null. The record has no field for it |
| Paired result | `study.compare` over the runs, with the plan that was registered for that domain |
| Rights, and the owner's approval of the limits | `--problems`, by digest. A digest that is not listed was not checked. For the limits it is the digest under `limits` in the report, so one approval never covers other limits |
| Security review | The statement |

| Missing or unusable | What happens |
| --- | --- |
| Altered, incomplete or unknown run fields, or missing or inconsistent decision counters in the summary | The record is rejected with a code |
| Every run unavailable, no statement, other tasks, same evidence twice, two records for one approach | Listed under `rejected` |
| Runs dated in the future | Listed under `rejected` |
| The statement's reviewer or the evaluator wrote the route | A weakness of that route; on the simple route, of all |
| Tasks, seeds, evaluator or date differ from the plan, or the comparison was not registered | A gap; the domain counts as not measured |
| Synthetic, exposed, expired or withdrawn evidence, no independent evaluator | The simpler route stays, with the reason |
| Any of these on the simple route itself | `control_evidence_unusable` for every other route |
| No accepted task | No cost for each accepted task, so no proposal |

Each more complex route is compared with the one that would be in place in that domain, so that comparison must be in the
plan. The plans of all domains share one error rate of 5%. An incomplete comparison in another domain leaves negative
transfer unresolved and blocks a proposal. Reading a reviewed decision needs current rights for the deterministic
control, every accepted intermediate candidate and the proposed manifest. The earliest evidence expiry governs the
chain. An import that crosses that expiry is refused before a ledger entry is written. A later ledger read reports
expired or withdrawn evidence beside the saved proposal. It remains a historical recommendation.

`gefi-model routing-withdraw` takes back evidence for good. Evidence is identified by its runs alone, so the same runs do
not come back with another date, statement, route, revision or approach. A new measurement is new evidence. The command
takes the `evidence` or the `record` digest. It refuses a digest that no recorded decision used, unless `--unseen` says
that this is meant, because a typing error would otherwise look like a withdrawal.

**A record is hashed, not signed.** The digest shows that a record was not damaged. It does not show who wrote it: whoever
can write a record can also relabel its runs, change a number and seal it again. The import trusts the evaluator that the
record names only as far as the person who reviews the statement has checked where the file came from.

Rows of the ledger are never changed or replaced. Each is bound to its audit event, and a ledger that differs from its
audit trail does not open. Someone who can rewrite the whole file is noticed only by an `audit_head` kept elsewhere.

The report also names the cheapest next step for the tasks that still fail: restore the service, compare another route
that passes them, add a retry or a check, or probe with an ideal prompt and ideal sources. A route that was found this way
was picked after the results, so it needs a new plan with fresh tasks. Training is never a step.

Run `uv run python tests/adaptation/benchmark_import.py` for the two-route, 10,080-run rehearsal. The benchmark repeats
the import with reversed record order and requires the same decisions, denominators and effort. The bootstrap interval
is constant when every observed family has the same gain rate, so those comparisons use the exact constant interval.

On a shared Linux host, the median of three imports was 1,952.7 ms at
`ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` and 1,371.4 ms with the changes. Peak process RSS was 100,364 KiB and
98,604 KiB, respectively. All four decisions, the comparison statistics and the effort totals matched.

| Domain | Lexical vs. deterministic synthetic gain | Proposed route |
|---|---:|---|
| Exact money | 0 percentage points | Deterministic lookup |
| Quantitative | 0 percentage points | Deterministic lookup |
| Research | 99.76 percentage points, interval 99.04 to 100 | Deterministic lookup |
| Refusal | 0 percentage points | Deterministic lookup |

The research fixture deliberately makes the control pass three of 1,260 runs and lexical retrieval pass all 1,260.
Both have the same invented machine bill. That gives 2,940 vs. 7 synthetic microdollars per accepted run. No model
was called and no real cost, energy use or performance gain was measured by this comparison.

An owner may also limit the time of one attempt and the memory. Such a limit can only rule an approach out.

**Today** no approach has been measured on real tasks, so deterministic lookup stays in all four domains. Keep exact
money and quantitative results with their deterministic calculation or constrained tool. Compare lexical, graph,
embedding and reranking candidates for source discovery and grounding. A pinned open-weight classifier or foundation
model would need separately approved runtime, licence, cost and independent evidence. Consider an adapter only after
the untrained comparisons, verified persistent errors, explicit training rights and sealed split checks support a new
proposal. The workflow currently carries out no training.

## Training data

A record needs an admitted lesson or claim with an explicit training right. It is refused if it overlaps protected
evaluation content or another record. Refusals are counted, and one refusal is enough to block the gate: fix the dataset
instead of letting it shrink unnoticed.

`check_splits` compares text, incident family, lineage and time, and checks both splits against the sealed wave. A lesson
or claim shared by both splits counts as shared lineage even if each example has a different name. Both admission and
split checks look for digests protected by the custodian in the example's content and lineage. Word overlap cannot find
a paraphrase. Without an approved semantic judge, the check is `not_run` and the splits do not count as disjoint. No such
judge exists yet.

A dataset is registered as a derivative of its sources. The manifest of a trained arm must name that dataset. Losing one source or
right disables both.

## The gate

`decide` checks every prerequisite in `adaptation/gate.py` and lists the ones that fail. The first is the next thing to
measure. A positive answer needs one result for
every registered comparison, every family explained, real results, paired intervals, disjoint splits and a cost. Even then
`execution_authorized` is always false: training, evaluation on a fresh sealed wave and release each need separate
approval. Thresholds in a plan are proposals until the owner's decision is recorded.

```bash
uv run gefi-model adaptation-decide experiments/adaptation/current-evidence.json --id my-check --author my-name
```

Run all six arms on invented outcomes, to see the harness work:

```bash
uv run python experiments/adaptation/synthetic.py
```

Those numbers are written into the script. They say nothing about any model.

## Routes and rollback

`RouteRegistry` records which arm is in use. A promotion needs a person's approval of one exact manifest and one exact
result, measured against the route it replaces. Each approval works once.

- **Rollback** restores the newest earlier route that is still allowed, with its original receipts, as a new generation.
  If it is interrupted, the route stays as it was and the call can be repeated.
- **Revocation** stops the active route at once. There is no silent switch to another model; a person rolls back.
- An integrated registry refuses mock manifests and results. `conclude` and `route_at` do not act on them either.

## Limits

- No real model, task or evaluator has been used.
- A manifest has one training seed. To see variation between training runs, plan at least three trained manifests.
- The gate checks that results are complete and consistent. It cannot tell whether someone invented the counts; that is
  what the independent evaluator's receipt is for.
- With few families the interval is rough. The gate also requires that the plan could reach significance at all.
- Budgets are compared from recorded use. This code does not enforce them while a run is going on.
- Deleting weights does not remove what someone copied elsewhere.
