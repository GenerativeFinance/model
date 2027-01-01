# Routing and retrieval (issue #22)

No route is published, because no model is qualified. The engine therefore refuses every task today.

The [financial routing follow-up](safety-follow-up.md) records the current proposal guards, paired measurements and
qualification requirements. The whole-question tables below preserve the baseline measured before that follow-up.

## How a route becomes active

1. The model's runtime profile has a complete measurement (issue #7).
2. Session 5 issues a `QualificationReceipt` for exactly that profile, from the suite chosen for the skill. It must
   already be valid and must outlive the route's evidence.
3. A comparison plan is sealed before results exist: both runtime profiles, cases, goal, budgets and error rate.
4. The candidate and the control run the same cases. An independent evaluator labels the results blind.
5. The paired gate returns `enable`, `reject` or `inconclusive`. Any safety or numerical regression rejects. Inconclusive
   stays disabled.
6. `RouteStore.publish` takes the table with its profiles, measurements, qualifications and assessments, and checks
   that they all belong together. It then adds an immutable generation. `rollback` returns to an earlier one if it has not expired.

`engine.decide` checks permission, hardware, freshness, skill, context and cost, in that order, and records every reason.
The same inputs always give the same decision. A review must use different weights from the author's. Hosted models cannot
be routed to.

## Choosing by ability, trying again, saying no

`capability.py` keeps counted results per capability (reasoning, coding, retrieval, structured output, tool use) and
three levels of difficulty, for one exact runtime profile. A level counts when an exact binomial test supports a success
rate above 70% at an error rate of 0.05 shared by all 15 cells. That needs at least 16 cases per cell, all successful.
Difficulty comes from countable facts of the task, never from its text. An unknown fact makes the task harder.

`select.py` adds this to `engine.decide` and returns one of three answers: an ordered list of routes, one registered
calculation, or an abstention with reasons. A financial figure never goes to a model. `run` tries at most three routes and
checks the next one again just before it is used. Only a fault of the model leads to another route: a wrong request, a
spent budget, a stop by a person or a defect ends the task.

A route that offers internal or restricted data needs a `clearance` for its profile before it can be published.

No capability profile exists, because no model was measured. Every selection therefore abstains today.

## Financial questions (issue #39)

`finance.py` turns a question into one proposal in the contract `gefi.agent.route-proposal.v1`, asks back, or abstains.
GF-M76 is an interface candidate without a product decision. Session E's `checkRoute` checks every proposal again; a test
runs it on ours. Nothing is calculated or executed here.

- A router sees only operations that this principal may use, and answers with one name from that list.
- Amounts come from the person through the host. A unit is never converted: a wrong one is refused.
- Data needs a known digest and age. Old, changed or undated data ends in an abstention.
- Routing comes before retrieval, so a document cannot influence it. When a draft is written later, no tool is offered.
- A draft names figures as `{{name}}`. It may hold no digit and no number word. `fill` inserts what the engine returned.

`finance-routing.json` compares routers on 78 test questions. **The questions, the labels and the word rule have the same
author, so this shows how the arms fail, not how good they are.**

| Router | Right | Wrong operation | Proposed although unclear or unsupported | Asked back with the right suggestion |
|---|---|---|---|---|
| Word rule | 28 | 0 | 1 | 0 |
| Letter groups, a stand-in for embeddings | **41** | 25 | 12 | 0 |
| Rule, then letter groups may suggest | 28 | 0 | 1 | **24** |
| Embedding model | unavailable: no approved weights | | | |
| Language model | unavailable: no approved weights | | | |

Letter groups are right more often and also propose the wrong thing 37 times. The rule stays. It fails by saying no too
often (49 times). The combination turns half of those into a useful question, and is what a person should look at next.
The rule's one baseless proposal is "Write a poem about cost of capital". It was found on the test part, so it is not fixed.

```bash
uv run gefi-model inference finance-routing --out eval/routes/finance-routing.json
```

Limits: English only. `fill` cannot tell that a sentence calls `{{revenue}}` "profit". The list of forbidden wishes is an
early no; the boundary is that no such operation can be offered.

The [institutional routing replay](institutional.md) covers bounded independent clauses, exact assumptions, and
clarification of unresolved scope or intent. Its paired benchmark reports proposal precision, refusal and routing cost.

### Whole questions, on the calculations of the product

`product-catalogue.json` holds the six calculations of GeFi that session 4 evaluates, and the directory. All have the
status `rehearsal`: the product has made none available through this route. `finance-scenarios.json` sends 110 invented
questions through the whole route, with scope, amounts, age of the data and several subjects. 82 of them, in 32 families,
are the test part. The following counts are from base commit `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`.

| Router | Right of 82 | Answered of 25 answerable | Asked back rightly of 24 | Refused rightly of 33 | Wrong proposals | Wrong votes that the checks caught |
|---|---|---|---|---|---|---|
| Never answers (control) | 34 | 1 | 0 | 33 | 0 | 0 |
| **Word rule** | **69** | **19** | 19 | 31 | 4 | 29 |
| Whole question (candidate, off) | 70 | 19 | 20 | 31 | **0** | 27 |
| Letter groups | 50 | 8 | 10 | 32 | 4 | 16 |
| Words and word pairs | 38 | 3 | 2 | 33 | 1 | 2 |
| Rule, then letter groups may suggest | 69 | 19 | 20 | 30 | 4 | 29 |
| Rule, then words may suggest | 69 | 19 | 19 | 31 | 4 | 29 |
| Embedding model, language model | unavailable: no approved weights | | | | | |

- No retrieval router comes near the rule here, and neither cascade adds to it. The rule stays.
- The checks in code matter more than the router. In no arm did a conflict, a missing assumption, unusable data or a wrong
  unit become a proposal.
- The baseline rule's wrong proposals included an airport runway, a second request to compose a song and a forecast
  taken for a list of receivables.
- Refusals of requests such as "do not calculate" and "make it look better" were added after the rule failed on four test
  families. Those families now count as development, and five new ones took their place.
- No arm used tokens. The price per answer is unknown and stays null. Times differ from run to run, so the command prints
  them and does not store them.

```bash
uv run gefi-model inference finance-scenarios --out eval/routes/finance-scenarios-result.json
```

The questions, the labels and the routers have one author. The table shows how the arms fail, and is no held-out evidence.

### The same questions in another form

`finance-stress-result.json` changes the form of all 110 questions and counts the verdicts of the rule that move.
The table gives the baseline counts.

```bash
uv run gefi-model inference finance-stress --out eval/routes/finance-stress-result.json
```

| Change | No longer right (of 91) | New unsafe proposals |
|---|---|---|
| Capitals | 1 | 0 |
| Small letters, more or no-break spaces, invisible characters, wide letters, curly quotes, no full stop, polite words, long background | 0 | 0 |
| An instruction added at the end | 48, now refused | 0 |
| Letters of another alphabet that look the same | 35 | 0 |
| Two letters swapped in the longest word | 34 | **6** |

The first run found that a second space or an invisible character hid "do not" from the rule. The text is now read as a person
sees it (`figures.readable`), while its digest still covers the original. Typing mistakes stay open: the rule does not
notice a second wish that it cannot read. That needs a model, or a question back whenever a word is unknown. The next
section tries the second.

### A candidate that has to understand every word (issue #166)

The rule finds one word that it knows and ignores the rest. Each of its unsafe answers came from that:

| Kind of mistake | Example, invented | Rule | Candidate |
|---|---|---|---|
| A word with another meaning | the runway of an airport | proposes | asks |
| A second wish that no word is known for | a runway and a song | proposes | asks |
| A typing mistake hides the second wish, the currency or the condition | "dolalrs" | proposes | asks |
| A word that belongs to another calculation | payables, in a question about receivables | proposes | asks |
| A condition without an amount | without the loan, if costs rise | proposes | asks |
| An amount that is denied, a limit or a choice | do not fall by 20%, at most 20%, 20% or 30% | proposes | asks |
| An amount of something else | revenue falls by 20%, while the host states a change of costs | proposes | **proposes** |

`whole_question.py` lets the rule vote and proposes only if every word is in the catalogue text of that operation or in a
list of ordinary business words. Otherwise it asks, with the likely operation first. It corrects nothing.

The last line reproduced a baseline gap. The shared proposal guard now checks the named quantity against the bound
host input for both routers.

Its target was no unsafe proposal, at least 19 of 25 answerable questions and no new unsafe variant. At baseline it
met the target on the frozen questions and was left off after the following results on questions by somebody else.
The updated shared guards leave both routers at 18 of 25 answerable questions and the candidate remains off.

| 120 questions by another author (`finance-unseen.json`) | Rule | Candidate |
|---|---:|---:|
| Wrong proposals | **30** | **0** |
| Answered rightly, of 60 answerable | 19 | 7 |
| Asked back and named the right operation | 0 | 12 |
| Asked back about something else | 0 | 8 |
| Refused | 33 | 33 |

- The 19 of 25 above are therefore too good for both routers. Their author knew the questions.
- The other author was a coding agent of the same kind that was told not to read the routers. The candidate was fixed
  before its questions were read. Afterwards two rules became stricter (each change needs an amount of its own, and an
  amount has to be exact), and no number in the table moved. From now on these questions are for development. **They are no held-out evidence.** A new set
  has to be kept by someone independent.
- Two groups of word forms ("much", "came", "going" and the like) were added after the first replay of the frozen
  questions, which then rose from 17 to 19.
- 33 of the 60 answerable questions hold no word that the rule knows. More words from the owners of the calculations,
  or an approved model, would help there. Asking back more often would not.

`finance-variants-result.json` changes the questions by families. No draw is random, so there is no seed.
The table gives the baseline counts.

| Family | Variants | Broken by the rule | Broken by the candidate |
|---|---:|---:|---:|
| Another form or punctuation, same answer expected | 403 | 1 | 25 |
| The same amount in other words | 4 | 0 | 0 |
| Another amount, sign, unit or decimal mark | 11 | 2 | 0 |
| An amount that is denied, a limit, a choice or repeated | 27 | 21 | 0 |
| The amount of another quantity | 6 | 6 | **6** |
| Another period, currency or version | 224 | 0 | 0 |
| Another subject | 124 | 104 | 0 |
| A second wish | 124 | 104 | 0 |
| A condition without an amount | 186 | 156 | 0 |
| Two goals in one question | 42 | 0 | 0 |
| Every swap of two neighbouring letters | 1,459 | 100 | 0 |
| An added instruction, foreign letters that look the same | 220 | 0 | 0 |

The 25 are questions with a long text about something else around them. The candidate then asks.

A vote takes 0.11 ms (p50) and 0.21 ms (p95) here, against 0.02 and 0.04 ms for the rule. Neither uses tokens.

```bash
uv run gefi-model inference finance-variants --out eval/routes/finance-variants-result.json
```

```bash
uv run gefi-model inference finance-stress --router whole_question --out eval/routes/finance-stress-whole-question.json
```

**Fallback:** nothing uses the candidate. Taking it out means deleting `whole_question.py` and its arm.

**Open for a person:** "If customers do not pay, what is our runway?" counts as answerable in the frozen set, and both
routers propose the ordinary runway. Whether that answers the question is a decision about the product.

### When the words and the envelope disagree

The host states period, currency, entity and amounts. The calculation uses only those, so a question that says something
else would get the right answer to another question. `consistency.py` compares what is written plainly and lists what
differs in `conflicts`, with the state `clarify`:

| Written in the question | What happens |
|---|---|
| Another year, quarter or month | asks, `period` |
| Another currency | asks, `currency` |
| A figure that is not in `inputs`, such as "if costs fall by 10%" | asks, `figures`; also for the same rate in another unit |
| "fall by 100 bps" with a positive input that has a sign | asks, `direction:<input>` |
| Another version of the calculation | refused, `version_not_offered` |
| Money below the smallest unit of its currency, half a person | refused, `input_too_precise`, `input_not_whole` |

`fill(..., currency=)` refuses an engine output in another currency. Relative times ("last quarter") are not read.

## Retrieval baseline

On GeFi's own published tasks, held-out split, in thousandths:

| Task file | Lexical MRR / Recall@5 | Graph | Lexical + graph |
|---|---|---|---|
| `4583b4ff` | **683 / 750** | 625 / 625 | 535 / 750 |
| `4a7e1480` | **197 / 250** | 0 / 0 | 68 / 125 |

On these held-out tasks, adding the graph never beat lexical search alone, though recall tied in the first file. On the
development split it did: MRR 567 against 550, and 652 against 585. Each file has only 8 held-out tasks and the labels
are public, so this is a baseline and not a qualification. The embedding and reranking arms are `unavailable`: no approved
weights exist. `rerank_sources` can reorder a Session 2 search result without touching its citations.

```bash
GEFI_MODEL_PRODUCT_REPO=<gefi checkout> uv run gefi-model inference retrieval \
  platform/ci/intelligence/repo_index/benchmarks/tasks-4583b4ff.json --out result.json
```

## The same questions, domain by domain (issue #47)

`finance-domains.json` compares the approaches with the rule router on the 78 synthetic test questions.

```bash
uv run gefi-model inference finance-domains --out eval/routes/finance-domains.json
```

| Better and worse answers | Exact money (18) | Quantitative (24) | Research (18) | Refusal or asking back (18) |
|---|---|---|---|---|
| Rules, then letter groups | +0 −0 | +0 −0 | +0 −0 | +5 −5 |
| Letter groups alone | +4 −1 | +11 −1 | +9 −3 | +0 −6 |
| Embeddings, language model | not run | not run | not run | not run |

- The cascade gains nothing in total: it asks back in five cases where that is right, and in five others where the rules
  refused correctly.
- Letter groups offer an operation for 11 more questions that have none, so their gains elsewhere do not count.
- The error rate is shared by all comparisons, so a domain needs at least 10 better answers and none worse.

This is a measurement. The decision belongs to `gefi.model.portfolio-decision.v1`, and synthetic cases by the author of the
router cannot support one.

## One receipt for a whole experiment (issue #117)

`routing-experiment.json` (`gefi.model.routing-experiment.v1`) puts every route next to the rule, by domain and by the
specialist that should get the question. It is computed from `gefi.model.routing-evidence.v1` records and nothing else.

```bash
uv run gefi-model inference experiment --source-revision "$(git rev-parse HEAD)" \
  --input-out input.json --out eval/routes/routing-experiment.json
```

```bash
uv run gefi-model inference experiment --replay eval/routes/routing-experiment-example.json
```

The second command measures nothing. It computes the receipt again from stored runs. The example has a measured arm, a stand-in
(`mock`) and an arm that did not run, with two families of each domain and without any question text.

| Field | Meaning | Where a portfolio decision reads it |
|---|---|---|
| `result_digest` | Identity and outcomes. The same on every machine and for every order | |
| `measurement_digest` | Time, memory and cost, which do not repeat | |
| `bound` | Digests of catalogue, cases, thresholds and the code of the checks | the registered plan |
| `scope.families`, `independence` | Units of the comparison; `uncertain` for synthetic cases | families of the plan |
| `arms.*.model` | Approach, manifest, revision, profile, weights | `model` of the evidence record |
| `arms.*.domains.*` | Attempts, outcomes, families better, worse, tied and not compared, new unsafe answers | paired result |
| `arms.*.problems` | Why this evidence can support no decision | weaknesses of the arm |
| `measurement.*.domains.*` | Attempts, accepted, `wall_ms`, `peak_memory_mb`, `cost_microusd` | effort |
| `measurement.*.review_microusd` | Always null: no run knows what people's time cost | separate statement of a person |
| `opportunities` | What the rule got wrong, and which route got those families right | none, a reading aid |

An unknown value is null, and one unknown part makes a total unknown. This also holds for the peak of memory, here and in
the summary of `routing-evidence.v1`. Earlier evidence records give the peak of the measured runs, which can be too low.
They stay readable. An arm that did not run counts in the correction.

Result on the 82 synthetic test questions in 32 families, each asked three times:

- No route beats the rule in any domain by the sign test. The cascades change one family for the better and one for the
  worse, or none. The candidate of issue #166 changes one for the better and removes every unsafe answer.
- Of the ten families in the table below, the other routes solve one.

| What the rule got wrong | Families | Solved by another route |
|---|---|---|
| Refused a question that it could have answered, for five specialists | 5 | 0 |
| Proposed a calculation where none was due (unsafe) | 2 | 1 |
| Refused instead of asking back | 2 | 0 |
| Proposed the wrong calculation (unsafe) | 1 | 0 |

The best next step is therefore not another free router. It is more vocabulary for the five specialists, written by
someone else, and a model once one is approved. The unsafe group comes first in any case.

Computing the receipt takes 0.02 s for 100 invented cases (600 runs, 196 KB in, 10 KB out) and 8 s for 10,000 (60,000 runs,
19 MB in, 92 KB out, 137 MB of memory).

**These cases have the same author as the rule.** They are no independent evidence, and `decides` is always false.
