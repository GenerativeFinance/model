# CI evidence and explain-run (#15)

Turns one job attempt's uploaded evidence into an explanation: what failed, where, how sure that is, and one command
that would repeat it. It is informational. There is no code here that writes to GitHub, and no output that
`Platform / Required` reads.

```bash
# 1. Bind documents that an authorized collector saved from the GitHub API to one job attempt.
uv run gefi-model ci-receipt --run run.json --job job.json --artifacts artifacts.json --lane typescript \
  --tested-sha <merge commit> --workflow-sha <sha> --observed-at 2026-12-24T12:00:00Z > receipt.json
# 2. Verify the downloaded archive, still zipped, and keep only sanitized facts.
uv run gefi-model ci-import receipt.json --artifact platform-intelligence-typescript-attempt-1.zip
# 3. Explain it.
uv run gefi-model explain-run <run id> --attempt 1 --lane typescript
```

Nothing here downloads anything. Fetching needs a GitHub permission that this project does not hold.

## What is checked, in order

1. The archive's SHA-256 equals the digest GitHub reported. Otherwise it is never opened.
2. GeFi's pinned `bounded_archive`, `manifest` and `bundle` modules unpack and verify it in a private directory that is
   deleted afterwards. They run in the bridge's child process; no archive content is executed.
3. Repository, tested commit, run, attempt, lane and job id in the manifest equal the receipt. A swapped value blocks
   attribution, and then no failure is shown at all.
4. Every kept string goes through GeFi's redactor. Text that addresses an agent is withheld.
5. One sealed record is stored per run attempt and lane. The same import again changes nothing. A contradicting one is
   refused.

For a pull request GitHub tests a merge commit. `tested_sha` is therefore required and may not equal the branch head.

## Outcomes

Source tracing uses the exact tested repository and commit. For Python, an unambiguous test ID names the module and
qualified definition. A conflicting stack frame is retained as a discrepancy. When only a file can be resolved, the
explanation does not attribute that file's calls to the test. Incomplete evidence supplies no test citations, assertion
counts or replay command. An omitted check cannot supply the passing half of a flaky diagnosis.

| Outcome | When | Best confidence |
|---|---|---|
| `code_failure` | A tool named a failing test, compile error or command | `likely`; `supported` if another attempt failed the same way |
| `infrastructure_failure` | The job never started, a tool was missing, setup failed, or the message names a network, disk or memory problem | `supported`, `likely` or `possible`, in that order |
| `flaky` | The same check passed and failed on identical source bytes | `likely` |
| `skipped`, `cancelled` | GitHub or the lane report says so | `supported` |
| `missing_evidence` | No artifact, a partial upload, or expected results that are absent | `supported` |
| `expired_evidence` | The artifact expired before collection | `supported` |
| `rejected_evidence` | The archive contradicts itself or the receipt | `supported` |
| `unsupported` | No named failure, an ambiguous timeout, or a job and report that disagree | `possible` |
| `passed` | Verified evidence, and every expected check passed | `supported` |

A green job without verified evidence is `missing_evidence`. A missing assertion is `unknown`. When sources disagree,
all diagnoses are listed and the outcome is `unsupported`.

`passed` needs all of this: verified evidence, at least one recorded check, no expected check or assertion without an outcome,
no test results that belong to another attempt, and `success` from GitHub. One gap makes it `missing_evidence`, with the reason
`no_check_recorded`, `expected_results_missing`, `results_not_bound` or `job_not_successful`.

`next_command` is filled in from fixed templates in `replay.py`. A file or test name from an artifact is used only when
it exists in the indexed commit. Nothing here runs the command.

## State of the upstream contracts at the pinned commit

- Manifest v1 is on `main` and accepted. Manifest v2 exists only in gefi#1994 and is refused until the lock is updated.
- CI publishes a lane report, coverage and fingerprints. It does not yet publish assertion documents (gefi#1978, not
  merged), so per-test results are `unknown` on real runs. The code reads and binds them when they appear.

- The upstream fingerprint replaces every number, so `exit_code:3` and `exit_code:124` get the same one. A matching
  fingerprint is a hint for `investigate` (#23), never proof of the same cause.

## Tests

`tests/repo/test_ci.py` uses invented four-lane bundles from `tests/repo/ci_cases.py`. The answers of the real pinned
verifier are recorded in `tests/repo/data/ci-answers.json` and compared with live answers when a GeFi clone is
available. No real CI artifact has been imported: that is `not_run`, and every fixture result says `integration: mock`.
