# Independent federated study review

The review uses synthetic financial research metadata under issue
[#44](https://github.com/GenerativeFinance/model/issues/44). Model main at
`699019d6e04992da2be629201796fd5bb1ca2e40` and the proposed durability change at
`52e3375172096dca87487d202dd0576cbbf6687f` were exercised separately. [PR #312](https://github.com/GenerativeFinance/model/pull/312)

## What the software tests establish

| Boundary | Synthetic control | Expected result |
|---|---|---|
| Identity and participation | A contribution declares the wrong institution while a different participant has no contribution or dropout record | Refuse scoped admission and report both identity and participation defects |
| Regional permission | One institution grants a US-labelled data scope for a study that requires the EU-labelled scope | Withhold eligibility. An uninvolved institution's own view stays byte-identical |
| Consent time and recovery | Interrupt after writing a decision inside the SQLite transaction. Reopen with the previously retained head and retry | The uncommitted decision disappears. Exactly one round is recorded after retry. Replay ends at the earliest consent expiry |
| Withdrawal and replay | Withdraw a participant who had dropped out, then reopen the book | Refuse replay and require a fresh decision. The earlier result omitted the withdrawn participant |
| Protocol evidence | Bind the coordinator record to a malformed response or a response of the wrong shape | Record one refused attempt, even on repeated submission. Keep release withheld |
| Exact budget | Compare a synthetic receipt with a study or participant institution limit that differs in its last decimal place | Refuse the recorded bound when the receipt exceeds either limit |
| Journal continuity | Change a prior release's recorded noise or raise the study budget by one decimal increment | Reject the changed accounting history or raised budget |

Regional labels exercise exact scope membership. Real jurisdiction and residency enforcement would need authenticated
institution policies and verified data placement. The synthetic version bindings also check the public contracts at the
read-only GeFi pin `a81d26931d59006789e1157a0260df00c39da205`.
[Coordinator](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/services/fl-coordinator/coordinator.py#L1)
[Protocol fixtures](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/contracts/v1/fixtures.json#L1)

PR #312 moves the final time check under the write lock and retains newly observed expiry across restarts. Its replay
check fences a changed book head. The independent precision cases inspect the values that determine eligibility before
that time and head check. Exact decimal comparisons cover authority and recorded-history fields. The existing numerical
plausibility check for a reported bound remains a separate step. Updating decision code changes the bound rules digest.
Reassess earlier evidence from a retained checkpoint when changing rules.

All four precision controls failed on both main and PR #312. The six other independent controls passed on both.
All ten passed on the candidate and when tested with PR #312's durability changes in a scratch source snapshot.
The extreme budget values exercise the declared decimal precision. They carry no real budget recommendation.

## Reproduce the checks

```bash
uv run pytest -q tests/isolation/test_federated_independent.py tests/isolation/test_study_time.py \
  tests/isolation/test_federation_rounds.py tests/isolation/test_study.py \
  tests/isolation/test_assurance.py tests/isolation/test_protocols.py
```

Set `GEFI_MODEL_PRODUCT_REPO` to a read-only clone containing the product pin to include the two product citation and
schema checks. For comparisons, run the new test file and the matching existing suite against an archive of each
revision. Use the same synthetic fixtures and a fresh private temporary directory.

## Bounded scaling experiment

```bash
uv run python cases/federation/studies/benchmark_review.py --cohort 10000 --institutions 5000 --repeats 2
uv run python cases/federation/studies/benchmark_review.py --journal 2048 --repeats 5
```

The cohort control deliberately has many distinct institutions. One tally uses roster identity to count contributions
and distinct institutions, then evaluates each policy against those exact counts. Malformed or out-of-scope identities
still pass through the same refusal checks. The protocol exchange is explicitly unavailable in this timing arm because
the public simulation supports at most 64 clients. Compare the decision fingerprints after excluding the exact rules
digest. All other fields must match for the ordinary cohort control.

For each cohort, two baseline and two candidate runs alternated as baseline, candidate, candidate, baseline. Each run
timed two assessments. The table gives the mean of the two run medians for each version.

| Participants / institutions | Baseline CPU | Candidate CPU | Baseline wall | Candidate wall |
|---:|---:|---:|---:|---:|
| 100 / 50 | 56 ms | 99 ms | 161 ms | 183 ms |
| 1,000 / 500 | 1.44 s | 1.11 s | 4.15 s | 2.90 s |
| 10,000 / 5,000 | 46.98 s | 7.54 s | 78.75 s | 11.68 s |

Every cohort fingerprint matched. The largest control reduced contribution visits for institution policy checks from
49,995,000 to 9,999. The 100-participant timings regressed in this run. Elapsed times include competing work on the
shared host.

The journal control times a complete verification against a separately retained head and a repeated authority
observation that writes nothing. The samples use up to 2,048 synthetic observations. A future journal experiment could
compare the existing second read connection with verifying through the same transaction that checks and writes the
decision. It should measure lock time and retain the same full walk, expected-head check and refusal behavior on damaged
or restored state.

The journal medians use five repetitions on the shared Linux host.

| Authority events | Verify journal wall / CPU | Repeated observation wall / CPU | SQLite size |
|---:|---:|---:|---:|
| 16 | 0.99 / 0.99 ms | 4.88 / 1.82 ms | 32 KiB |
| 256 | 24.66 / 8.93 ms | 50.24 / 11.97 ms | 132 KiB |
| 2,048 | 264.00 / 102.38 ms | 425.44 / 177.66 ms | 864 KiB |

## Release evidence still required

Every tested result carries `integration: mock` and `release: withheld`. The real participant identity and consent
process, jurisdiction and retention controls, independent secure-aggregation evidence, and a reviewed backend running
the exact protocol remain unavailable in this review. A human with release authority must independently approve any real
release. Retain the journal head outside the database and verify it after restoration. Keep real participant records,
commitment keys and consent attestations inside approved private boundaries.
