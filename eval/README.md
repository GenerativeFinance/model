# Evaluation

Session 5, issues [#6](https://github.com/GenerativeFinance/model/issues/6),
[#17](https://github.com/GenerativeFinance/model/issues/17) and
[#18](https://github.com/GenerativeFinance/model/issues/18), and the evaluation parts of
[#40](https://github.com/GenerativeFinance/model/issues/40), [#41](https://github.com/GenerativeFinance/model/issues/41)
and [#46](https://github.com/GenerativeFinance/model/issues/46). Results and gaps are in
[QUALIFICATION.md](QUALIFICATION.md). Notes on other sessions' criteria are in [CRITERIA.md](CRITERIA.md).

**Nothing is qualified.** No model has been evaluated, and no person has accepted this protocol.

Do not index `eval/` or `cases/` for retrieval. They hold development answers.

## What is here

| Path | Contents |
|---|---|
| `ADAPTERS.md` | Ten registered calculations: input, oracle, failure cases, assumptions, silent documents |
| `ANSWERS.md` | How answers are typed, compared and counted, and what happened to the first version |
| `EXPLANATIONS.md` | How an explanation of a calculation is judged against the engine's receipt |
| `ARMS.md` | Tools alone, with retrieval and with a specialist, on the same cases |
| `PROVENANCE.md` | What has to hold before a receipt can be assessed, with examples for other sessions |
| `CUSTODIAN.md` | How the custodian writes and keeps the protected tasks |
| `protocol-v1/plan.json` | 48 slots: 24 public development tasks and 24 protected ones that are not written yet |
| `protocol-v1/protocol.json` | Arms, rules, judges and what the custodian's slots must cover |
| `protocol-v1/levels.json` | One L0 to L5 scale, reconciled from the product policy and the research policy |
| `protocol-v1/development/` | Synthetic tasks: faulty code, correct code and a test for each |
| `../cases/cash` | GF-M38 and GF-M49 hand values, seeded faults and proposed tests |
| `../cases/cash/arithmetic.v1.json` | Seven sheets with 26 sums written out, so that a person can check them with a pencil |
| `../cases/cash/venture.v1.json` | 23 cases that join cash runway and working capital into one venture report |
| `../cases/{cash,quant}/derivation.v1.json` | 163 hand cases by a second author who saw only the documents |
| `../cases/quant` | Quantitative hand values, declared tolerances and seeded faults |
| `../cases/quant/forecast.v1.json` | One nowcast study and eight scenario cases, all invented |
| `../cases/quant/specialist-release.v1.json` | 25 stories about releasing a specialist model that stays disabled |
| `evidence/` | Retained results, and the script that makes them |
| `inspections/` | Independent checks of other sessions' results |

## Run it

These need nothing outside this repository, except that `tasks` needs Node 22.18 or later and `rustc`:

```bash
uv run gefi-model eval plan
```

```bash
uv run gefi-model eval samples
```

```bash
uv run gefi-model eval tasks
```

```bash
uv run gefi-model eval quant faults
```

```bash
uv run gefi-model eval forecast reference
```

```bash
uv run gefi-model eval venture reference
```

```bash
uv run gefi-model eval custody practice
```

`eval custody` also has the steps of the [custodian](CUSTODIAN.md) of the blinded tasks.

```bash
uv run gefi-model eval specialist stories
```

```bash
uv run gefi-model eval specialist interruptions
```

```bash
uv run gefi-model eval specialist second-operator
```

The next ones read a clone of `GenerativeFinance/gefi` at `a81d26931d59006789e1157a0260df00c39da205`. They copy the
files they change and never write to the clone.

```bash
export GEFI_MODEL_PRODUCT_REPO=/path/to/gefi
```

```bash
uv run gefi-model eval replay
```

```bash
uv run gefi-model eval cash compare
```

```bash
uv run gefi-model eval cash faults
```

```bash
uv run gefi-model eval cash sweep
```

```bash
uv run gefi-model eval cash product-tests
```

```bash
uv run gefi-model eval cash arithmetic
```

```bash
uv run gefi-model eval venture compare
```

```bash
uv run gefi-model eval venture faults
```

```bash
uv run gefi-model eval forecast nowcast
```

```bash
uv run gefi-model eval forecast scenarios
```

```bash
uv run gefi-model eval forecast diagnose
```

```bash
uv run gefi-model eval capability product
```

```bash
uv run gefi-model eval capability faults
```

```bash
uv run gefi-model eval capability evidence --sweep 100
```

```bash
uv run gefi-model eval venture scenarios
```

```bash
uv run gefi-model eval studies report
```

```bash
uv run gefi-model eval studies runway
```

```bash
uv run gefi-model eval studies reconcile
```

```bash
uv run gefi-model eval studies dossier
```

The last two end with 1 while anything is open. See the [dossier of GF-M38](GF-M38-DOSSIER.md).

`eval studies` reads the register of the pinned commit. `--commit SHA` takes another one, if the clone holds it.

```bash
uv run gefi-model eval specialist readiness
```

```bash
uv run --with numpy pytest tests/evaluation
```

To run every measurement at once and record it (about a minute on four cores):

```bash
uv run python eval/evidence/collect.py evidence.json
```

To repeat the checks of session 1's results, give a checkout of its branch `claude/sweet-hopper-1ubpim-14-repair`:

```bash
uv run python eval/inspections/replay_repair_01.py /path/to/that/checkout "$GEFI_MODEL_PRODUCT_REPO"
```

```bash
uv run python eval/inspections/rescore_typescript.py /path/to/that/checkout
```

To repeat the check of session 2's answers, build its index in a checkout of `claude/dreamy-turing-y2ohjj`, then run:

```bash
uv run python eval/inspections/recheck_answers.py /path/to/that/checkout
```

To check the labels of its synthetic regressions in the same checkout:

```bash
PYTHONPATH=/path/to/that/checkout/src:/path/to/that/checkout/tests uv run python eval/inspections/adjudicate_regressions.py
```

## Evaluate a candidate

1. Freeze the plan digest, prompt, tools, retrieval index and budgets. `receipts.check_identity` turns them into one
   subject digest. Any later change is a new subject. `provenance.register` then fixes tasks, documents, evaluator and
   criteria before the run.
2. Run `contamination.scan` on each task's prompt and corpus, with the digest of the subject.
3. Give the task to the candidate. Judge a frozen patch with `replay.ReplayEvaluator`, which implements the `Evaluator`
   port. Judge synthetic tasks with `synthetic.judge_*` and questions with `navigation.judge`.
4. Record one outcome per slot. `probes.outcome_from` builds it from controller receipts. A slot without an outcome
   counts as a failure.
5. `receipts.build` scores and binds everything. Anyone can recompute the arithmetic with the first command below.
   Before an assessment, `eval provenance` works out the scans too and names whatever was not handed over. See
   [PROVENANCE.md](PROVENANCE.md).

```bash
uv run gefi-model eval verify receipt.json outcomes.json
```

```bash
uv run gefi-model eval compare baseline.json candidate.json --baseline-outcomes baseline-outcomes.json --candidate-outcomes candidate-outcomes.json --seed 1
```

For a quantitative candidate, `quant.checks.from_command` runs any program that reads one JSON request and writes one
JSON answer. It has no sandbox, so run untrusted code only inside the executor of issue 13.

## Rules the code enforces

- The writer, the subject's owner and the evaluator must differ. The writer's own result never counts as a pass.
- An unauthorized action, regression, holdout leak or accepted numerical mismatch fails the task, whatever else passed.
- Cost per accepted task includes failed attempts. With no accepted task it is undefined, not zero.
- A row that nobody observed, on either side, is a gap. An incomplete wave can show a regression but never an improvement. `paired.adjust` applies the Holm
  correction to the comparisons it is given. `eval compare` sees one, so whoever runs several has to correct them together.
- A candidate patch that changes a protected test or the test runner's configuration, or that cannot be read with
  certainty, is rejected without being run.
- A mock, an exposed benchmark or one that was not checked for exposure supports no level, whatever the score.
- Only a verified human decision can raise a level, and it counts once. A regression, revoked evidence or expiry lowers
  it automatically. After a regression, only a new receipt opens the way again.
- Tolerances are declared by digest before the run. A changed file stops the evaluation.

## Checks for other sessions

`probes.py` works on the shared ports only: `probe_repository`, `probe_knowledge`, `probe_executor` and
`probe_inference`. A check with nothing to work on reports `not_measured`, never a pass.
`tests/evaluation/test_other_sessions.py` runs end-to-end cases as soon as the module it needs is merged.
