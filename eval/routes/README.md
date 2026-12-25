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
