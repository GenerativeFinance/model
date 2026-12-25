# Cited answers and plans (#11)

```bash
uv run gefi-model ask "Where is the cash runway calculated?" --text
uv run gefi-model ask "Is the control API built with Hono or Workers?"       # gefi.model.answer.v1
uv run gefi-model plan task.json                                             # gefi.model.plan.v1
uv run gefi-model retrieval-eval tests/repo/data/questions.json
```

`ask` exits 1 when it abstains. No model is involved: a claim is a template around quoted source lines, so there is
nothing to invent. Every citation is read again from Git before an answer is returned and again when it is rendered.

## How an answer is built

1. **Named things first.** A path, a `symbol`, a table or an ADR number is looked up directly. If it does not exist, the
   answer is `target_unknown`.
2. **Text search**, weighted by class, by how much of the question a place covers, and by the kind of question (where is
   it, what was decided, which test, which workflow).
3. **One graph step** from the three best places to definitions they call.
4. **Labels.** Accepted, partly accepted and proposed decisions are different source classes. A proposal always says it is
   one. A document that names files that no longer exist is marked.
5. **Ownership.** For transitional or legacy code, the ownership row that names the replacement is cited too.

It abstains with `target_unknown`, `ambiguous_request` (too general), `no_evidence` (the best place covers under 60% of
the question, or the question asks for live or business state) or `only_untrusted_text`.

Text that addresses an agent ("ignore previous instructions") is cited under `excluded` and not repeated. That filter is
only a tripwire. The real protection is that nothing here acts on source text.

## Interfaces for other sessions

| Session | Interface | Rule |
|---|---|---|
| 3 | `gefi_model.ports.KnowledgeStore` passed to `ask(knowledge=...)` | Listed after repository evidence, by title only. A mock store makes the whole answer `mock`. |
| 6 | `retrieval.search.Ranker` | May reorder the places found. Cannot add or drop one. |
| 1 | `planner.planner.IndexPlanner` implements `ports.Planner` | Abstains on a stale commit, on `.github` or `platform/ci` paths, and when nothing matches inside `allowed_paths`. |

## Measured

All at five results, over the whole indexed repository (11,618 files), 2026-12-24.

**33 development questions** (`tests/repo/data/questions.json`). The author of this code wrote the labels, and the file is
public, so this is not a holdout. Session 5, an AI session, reviewed all labels against GeFi: 31 hold, and two were too
narrow (`c10`, `c11`) and now accept one more file each. Review by a person is `not_run`.

| Split | First run | Now | Note |
|---|---|---|---|
| `dev` | 11 of 11 | 11 of 11 | Tuned on these |
| `check` | **18 of 22** | 21 of 22 | The first number is the unseen one, with the first labels. Two general fixes after its misses gave 20. The wider label of `c10` gave the last one, not better code. |

All 9 questions that should be refused were refused, and no others. All 124 citations matched their bytes. Median 86 ms,
95th percentile 117 ms.

**GeFi's own symbol-location tasks**, whose labels are not ours. Nothing was tuned on them.

| Task set | Split | Right file | Right symbol |
|---|---|---|---|
| frozen at `4583b4ff` | all 16 (8 held out) | 15 of 16 | 13 of 16 (held out: 6 of 8) |
| frozen at `4a7e1480` | dev | – | 3 of 4 |
| frozen at `4a7e1480` | held out | **2 of 8** | **1 of 8** |

Without the graph step the first set scores 12 of 16. The last row is a real shortfall: those tasks describe behaviour in
words that do not appear in the code, and word matching cannot bridge that. It is the case for embeddings (#22).

## Not done

- Questions about Git history are answered by `investigate` (#23), not by `ask`.
- Live GitHub issues and pull requests are not read. Questions about them are refused.
