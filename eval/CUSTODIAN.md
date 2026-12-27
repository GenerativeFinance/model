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

## Commit to the answers

A commitment proves later that an answer was not changed. Do this on your own computer, in a clone of this repository.
Make one key, once, and keep it with the tasks:

```bash
python3 -c "import secrets,pathlib; pathlib.Path('custody.key').open('xb').write(secrets.token_bytes(32))"
```

Run this from the folder that holds the key, once per answer file:

```bash
uv run --project /path/to/model python -c "import sys,pathlib; from gefi_model.evaluation.contamination import commit; print(sys.argv[1], commit(pathlib.Path('custody.key').read_bytes(), sys.argv[1], pathlib.Path(sys.argv[2]).read_bytes()))" ci-diagnosis-p1 answer.txt
```

## What to publish

Only the slot names with their commitments, and the totals for language, difficulty and "cannot be decided". Do not say
which slot is which: that would give away part of an answer.

## When a model is ready

Someone other than the model's author runs it on the tasks in a closed environment, and two judges score the results. A
task that has been shown to a model provider or a session is used up. Replace it before the next candidate.
