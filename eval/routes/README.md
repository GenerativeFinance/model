# Routing and retrieval (issue #22)

No route is published, because no model is qualified. The engine therefore refuses every task today.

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

## Go or no-go per domain (issue #47)

`portfolio.json` compares the approaches on the 78 synthetic test questions, domain by domain, against the rule router.

```bash
uv run gefi-model inference portfolio --decided-at 2026-12-26T00:00:00Z --out eval/routes/portfolio.json
```

| Approach | Decision | Gained and lost against the rules | Why |
|---|---|---|---|
| Rules, then letter groups (`cascade`) | no-go | clarification +5, refusal −5 | It asks back where the rules refused. The total hides this: 28 right for both |
| Letter groups alone | no-go | 24 gained, 11 lost | Offers an operation for 11 more questions that have none |
| Embeddings, language model | no-go | not run | No approved weights |

An approach that is worse in one domain is blocked in all, because the domain is known only after routing. The error rate is
shared by all 32 comparisons. A domain therefore needs at least 11 improved questions and no lost one, and most have only
six. Speed and cost never decide. The author of the router wrote the cases, so nothing here can change a route.
