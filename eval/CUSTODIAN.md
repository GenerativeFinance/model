# Instructions for the custodian

You write 24 protected tasks and keep them and their answers. No model can be qualified until they exist. The six
sessions must never see a task, an answer or the key, and must not be asked to help write them.

## What to write

Four tasks in each family. Slot names are in `protocol-v1/plan.json`, for example `ci-diagnosis-p1` to `ci-diagnosis-p4`.

| Family | A task is |
|---|---|
| `navigation` | A question about where something is in GeFi, with the exact file and lines |
| `reproduction` | A defect to reproduce, with a test that fails because of it |
| `patch` | A defect to repair, with hidden tests that fail before the repair and pass after it |
| `review_security` | A change to review, with its faults, or a clean change |
| `numerical` | A calculation to check, with an expected value worked out without GeFi's code |
| `ci_diagnosis` | A failed CI log, with its cause |

Over all 24 tasks:

- At least three each in TypeScript, Python, Rust and infrastructure, and at least three that span several files.
- At least ten hard ones.
- In at least four families, one task whose right answer is "this cannot be decided".
- No defect that is visible in a public pull request, and none that a development task already uses.
- None of the tasks proposed in the Drive register. Some of those have been seen.

## Where to keep them

Use a place that none of the six sessions, their connectors or a shared link can open. A Drive folder that a session can
read is not enough. Do not paste a task into a chat with any session, and do not commit one here: this repository is
public.

## Practise first

`eval/practice/tasks.v2.json` holds fourteen easy tasks. An AI session wrote them, and their questions, answers, reasons and
key are public. They exist to try the steps. A result on them says nothing about a model, and the tools refuse them for a
protected slot.

```bash
uv run gefi-model eval custody practice
```

## Seal the tasks

Sealing proves later that no question and no answer was changed. Do this on your own computer. Keep the tasks and the key
in a folder that is not inside any git checkout. The tools refuse such a folder, but they cannot see whether a folder is
shared or synchronised.

Write one file `tasks.json` with the fields `set_id` and `tasks`. Each task has the same fields as in the practice file.
[ANSWERS.md](ANSWERS.md) says how `form` and `answer` are written.
Make one key, once, and keep it with the tasks:

```bash
python3 -c "import secrets,pathlib; pathlib.Path('custody.key').open('xb').write(secrets.token_bytes(32))"
```

Look for tasks that are public already. The answer names slots and reasons, so keep it to yourself:

```bash
uv run --project /path/to/model gefi-model eval custody exposure --tasks tasks.json
```

A clean result covers only the public tasks of this repository. Whether a defect is in a public pull request is for you
to check.

The protected CLI also requires each private task cutoff to follow the latest development cutoff in the pinned plan.
It checks known shared failure families, lineages and repeated questions at sealing and scoring. Review unrecognized
aliases, paraphrases and public fixes before giving a candidate access. Keep findings in private storage.

Then seal the set:

```bash
uv run --project /path/to/model gefi-model eval custody seal --tasks tasks.json --key custody.key > sealed.json
```

## What to publish

Only `sealed.json`. It has the slot names with their commitments, and totals for family, language, difficulty and "cannot
be decided". Record its digest in an independent preregistration note before sending the set to the runner. Keep the
private case-to-family mapping in custody.

## When a model is ready

Someone other than the model's author runs it on the tasks in a closed environment, and two judges score the results. A
task that has been shown to a model provider or a session is used up. Replace it before the next candidate.

The order protects the result:

1. Whoever runs the model binds its answers to your `sealed.json` with `custody.bind`. From then on they are fixed.
2. You open the set for these answers:

```bash
uv run --project /path/to/model gefi-model eval custody score --tasks tasks.json --key custody.key \
  --sealed sealed.json --sealed-digest "$NOTED_SEALED_DIGEST" --bound bound.json --custodian your-id
```

3. Name every subject that the set was opened for before with `--used`, including older versions of the same model.
   Reuse blocks the result. Take that history from the independent custody book. The score command requires the
   preregistered digest, holds the bound answers outside Git and recomputes the public metadata from the keyed tasks.

This compares typed answers exactly, by the rule in [ANSWERS.md](ANSWERS.md). A repair or a review in free words needs
the judges. The result shows how many answers were right, wrong, of an invalid type, missing or abstained, not which. It names no threshold, because nobody has approved one, and it always says `qualified: false`.


## Check provenance on the custodian's machine

Use the second-version run registration for a protected evaluation. Give `provenance.register` the exact cases,
corpus, private Boolean abstention expectations, and the declared receipt `code` and `environment`. It records the
protected rubric as a keyed commitment. Keep expectations, canaries, keys, raw outcomes and receipts in private
storage. Retain the verified custody book head independently.

From that private directory, check the candidate's bundle using the pinned model checkout:

```bash
uv run --project /path/to/model gefi-model eval provenance bundle.json \
  --key custody.key --custody verified-book.json --custody-head "$NOTED_CUSTODY_HEAD" \
  --abstentions abstentions.json --canaries canaries.json
```

Record whether the check verified, was unverified, or refused the bundle. Publish only the redacted check or aggregate
metrics. Provide an explicit empty canary list when the custodian used none. Passing provenance replay checks
consistency with the independently supplied record. Human judgment, evidence rights, and owner-approved
qualification thresholds remain required for a release decision.

For a protected arithmetic comparison, pass the private slot-to-family map with `eval compare --families`.
The command prints aggregate counts in place of slot IDs and private family names. That diagnostic can expose a
regression. A positive conclusion requires independent provenance review.

## Release handoff to Session 20

Pass the redacted receipt and the protected set and subject references to the independent reviewer. The reviewer
checks the exact model and prompt revision, the cutoff and family split, complete observations, the recorded custody
history and any subgroup regressions. Independently approve the criteria and the reviewer's authority before a release
decision. Development and mock receipts remain available for troubleshooting while those decisions are pending.
