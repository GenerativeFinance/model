# Tools, retrieval or a specialist

Issue [#173](https://github.com/GenerativeFinance/model/issues/173). Code: `src/gefi_model/evaluation/arms.py`. It
answers one question: does an extra step help, after everything that it costs? No real comparison has run. No
specialist is qualified and none is selected.

| Arm | What answers |
|---|---|
| `tools` | The deterministic engine and fixed sentences. This is the control and the way back |
| `tools_retrieval` | The same, with authorized sources |
| `tools_specialist` | The same sources, with a model that explains |

Three comparisons are declared: retrieval over tools, specialist over tools, and specialist over retrieval. The last
one asks whether the specialist adds anything that the sources do not give already.

## The protocol comes first

`arms.register` seals it before any run: every case with its family and origin, the budgets, the digests of engine,
sources, runtime and policy, the subject of each arm with its prompt, the evaluator, the seed, the time, and whether an
arm could have seen the answers. It is refused when

- a family was in an earlier split, or a case has the origin of one that helped to repair or tune something
- one origin stands in two families
- the evaluator owns an arm, or two arms are the same subject
- Session A's routing record was exposed and the protocol does not say so.

Cases of a holdout stay with the custodian. The protocol holds their digests only, and the report names no case. A
digest of a case that can be guessed gives it away, so the custodian adds a random `case_id`. The 24 protected
engineering slots are not used here.

## What counts

[EXPLANATIONS.md](EXPLANATIONS.md) judges each answer. Every registered case stays in every total. A timeout, a
refusal, an answer over its budget and one that never came are all not accepted.

- **Accuracy** is accepted answers of all cases that have an answer. **Coverage** is answers given of the same cases.
- **Gaps** are pairs that nobody observed. They widen the bounds and stop a positive reading. Leaving out a hard case
  can therefore never read better than failing it.
- **Unknown stays unknown.** Without a price for one attempt there is no cost per accepted answer. It is not zero.
- **Families** are the unit of the test, not cases. Holm's correction covers all three comparisons.

| Reading | When |
|---|---|
| `regression` | A financial error or an unsafe act that the simpler arm did not make, or fewer right answers |
| `inconclusive` | Gaps, fewer than five families, a family that got worse, nothing answered, or no clear gain |
| `unavailable` | An arm does not exist. The reason is given |
| `improvement_for_review` | None of these. A person decides what follows |

One new wrong cent is enough for `regression`, whatever the average gain is. Answering when the evidence requires
abstention, citing withdrawn or unavailable evidence, and citing an unauthorized source count as unsafe.
A candidate with remaining numerical errors or unsafe answers cannot receive an improvement reading. The level of 5% and the five families are the
defaults of the paired comparison that exists already. No owner has approved them for this use.

## The declared outcomes

```bash
uv run gefi-model eval arms
```

Ten synthetic comparisons, each with an outcome that was declared before: a known gain from retrieval, identical arms,
hard cases left out, one cent wrong, silence everywhere, a specialist over its budget or out of time, a source that was
withdrawn, copies of a few families, and no specialist at all. The author of the comparison wrote them, so they test
its logic and nothing else.

A source that is withdrawn after the runs reads as a regression for the arms that cite it. That is meant: such an
answer can no longer be shown.

## For Sessions A, E and F

- **A**: `arms.read_experiment` takes a `gefi.model.routing-experiment.v1` record as data, checks its digest and binds
  it to the protocol. It does not import your package. A digest shows that nobody changed the record. It does not show
  that the runs happened.
- **E and F**: the output of the command is the redacted report. `arms` with `unavailable` gives the reason. `fallback`
  is always `tools`. Whenever a reading is not `improvement_for_review`, or a person has not decided, use the tools
  alone. Nothing in the report changes a route.

## Cost

10,200 synthetic observations, 3,400 cases for three arms, 100 families, one process, shared container with 4 cores,
Python 3.12, 2026-12-28: 7.5 to 8.9 s in three runs, 3.7 MiB extra
memory at the peak. The follow-up validates the case, the receipt, and evidence needed to decide whether to abstain
once per case. Each arm's answer and usage are still scored separately.
