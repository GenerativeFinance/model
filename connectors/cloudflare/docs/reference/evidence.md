# What a green run shows

A green check says that no command failed. It does not say that a suite was empty or that a test was skipped.
[evidence.py](../../evaluation/evidence.py) reads the runners' own output and says that. For [#131](https://github.com/GenerativeFinance/model/issues/131).

## In CI

Both jobs, `check` and `connector`, end with a step that writes a table to the run's summary: selected, passed, failed and
skipped tests of each suite, and the reasons. The step fails if

- a suite of [expected.json](../../evaluation/expected.json) is missing, empty or has fewer passed tests than listed,
- a suite exists that is not listed. A suite of a branch that is not merged stands under `when_present`: it may be absent, and has to
  reach its number once it is there,
- a file skips a test for a reason that is not listed for that file,
- a test was cancelled, or a report is cut off or does not add up.

Lowering a number or adding a skip is a change of `expected.json`, so a reviewer sees it. The numbers are the lower of two
hosts, because GitHub's runners allow no unprivileged namespaces.

A strong computer runs the tests that need such a guest, so it does not notice that GitHub would skip them. Before a push, this runs the
Python suites without the rights that a guest needs, and judges them in the same way. It needs root and `setpriv`, and about three
minutes:

```bash
./connectors/cloudflare/evaluation/like-github.sh
```

| Reason | Meaning |
|---|---|
| `product_clone_missing` | Needs a clone of the read-only product repository |
| `model_runtime_missing` | Needs a model runtime. Nobody downloads weights for a test |
| `host_cannot` | The host does not allow what the test checks, such as namespaces |
| `optional_package_missing`, `optional_program_missing`, `optional_service_missing`, `optional_part_missing` | An optional piece is absent |
| `human_evaluation_missing` | A person has to do it |
| `unexpected` | Any other reason. It fails the step |

The summary also names what is never measured there. A green check implies nothing about those points.

## One commit, or several together

```bash
python3 evaluation/integrate.py --revision FULL_COMMIT --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE --out single.json
```

This tests one commit alone. No pull request takes part, and a name such as `main` is refused because it can move.

```bash
python3 evaluation/integrate.py --pins evaluation/pins.json --tooling . --python ../../.venv/bin/python --gefi GEFI_CLONE --out composite.json
```

This merges the pinned commits into a base and tests the result. Fetch first. A pin is refused if nobody recorded that they
read exactly this commit, if its branch has moved on, or if it changes files of another session that `foreign` does not
explain. With `--own FULL_COMMIT` it also merges a commit of Session F, which its author did not get reviewed. A base that `main` has left behind is reported as a problem.

Both work in a temporary worktree that is removed afterwards, with an empty environment, and never push.

A green combination can hide that one commit fails alone, and a merge can lose tests without a failure. This compares them:

```bash
python3 evaluation/compare.py --together composite.json --alone single.json
```

It names each check that fails alone, breaks together, was not run together, or has fewer passing tests than alone. Reports
that were made with different tools, or with pins that moved on, are not compared.

## The report, `cf.integration.report.v2`

| Field | Content |
|---|---|
| `mode` | `single` or `composite`. Never quote a composite result as the state of `main` |
| `base`, `on_main` | The tested commit or the base, and whether `origin/main` contains it |
| `sessions` | Composite only: commit, who read it and how, state of the merge, files outside the session's paths |
| `inputs` | Digest of the resulting tree, digests of both lock files, commit of the product clone, versions of the tools |
| `connector`, `cross_session`, `connector_python`, `repository_python` | One entry per suite: status, counts, skips by reason code and by file, seconds, and a digest of the command |
| `problems` | Everything that keeps the run from being evidence. Empty in a good run |
| `historic` | Only with `--historic`: which pins were stale |

Version 1 had no `mode`, no `inputs` and one free text per skip. Do not compare its numbers with those of version 2.

## Replay and rollback

To replay a report, run the same mode with the same commits and compare `inputs`. If the tree, locks, product and tools are
equal, the counts have to be equal, except that durations differ. Older pins stay in the repository, for example
[pins-wave5.json](../../evaluation/pins-wave5.json). Replay them with `--historic`.

To undo the CI step, remove the two steps called "What the tests showed". The tests themselves do not depend on it.

## The hosted jobs

```bash
gh api repos/GenerativeFinance/model/actions/runs/RUN > run.json
gh api repos/GenerativeFinance/model/actions/runs/RUN/attempts/ATTEMPT/jobs > jobs.json
gh api repos/GenerativeFinance/model/git/commits/FULL_COMMIT > commit.json
```

```bash
python3 evaluation/evidence.py hosted --run run.json --jobs jobs.json --commit commit.json \
  --sha FULL_COMMIT --tree "$(git rev-parse 'FULL_COMMIT^{tree}')"
```

Use the run's `run_attempt` for `ATTEMPT`. The report requires a successful push to `main` in GenerativeFinance/model
using `.github/workflows/ci.yml`. Both required jobs must match the commit and attempt and finish within 15 minutes.
The Git commit API response must bind the same commit to the expected local tree. Candidate runs, missing or different
trees, incomplete job lists, duplicate job names and jobs with missing timing fail this check. The report cross-checks
operator-supplied API files and the expected identity. Release approval still requires its own evidence and review.

## For the operator: protect both jobs

Nothing in this repository can require a check. An owner has to do that in the repository's settings: require a pull
request with one approval that is dismissed by a new push, require the checks `check` and `connector` from GitHub Actions,
require the branch to be up to date, and forbid force pushes to `main`. The job names are part of that setting, so keep them.
