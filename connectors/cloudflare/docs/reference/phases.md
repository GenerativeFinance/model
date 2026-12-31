# How far has a candidate come?

[#48](https://github.com/GenerativeFinance/model/issues/48) has five phases, and each one needs all the phases before it.
`evaluation/phases.ts` answers for one candidate, from the whole history. No phase is complete today: nobody has recorded one.

An answer is not a permission. `authorizes` is always `false`, and a person decides about each operation elsewhere.

## Offline readiness report

From a clean checkout in `connectors/cloudflare`, run:

```bash
node evaluation/report.ts --subject=stack --revision="$(git rev-parse HEAD)"
```

Read `readiness.phases` for the five ordered rows. Each row lists the predecessor, review and qualification blockers,
plus the required sample size, threshold, offline counts and qualification status for each requirement. Inventory,
permission refusals, audit receipts, deployment readback, recovery and duplicate effects have offline controls. A
`mock_only` result is a passing simulation against that requirement. `incomplete` has observations below the required
denominator or missing critical-miss counts. `not_run` has no observations for that requirement. The offline report
cannot assess CI or record a trusted human decision. Read exact hosted evidence separately using the
[CI evidence procedure](evidence.md).

The suite does not use a count of supervised workflows as a count of approved production actions. It leaves live
canaries, an approved deployment lab, separately labelled security cases and adjudication, owner approvals, and
independent capped shadow windows open. The phase thresholds and independent review requirements remain those in #48.

## Order

| Phase | Needs first | Then needs, with live evidence where #48 asks for it |
| --- | --- | --- |
| `read_only` | nothing | inventory, cross-scope negatives, receipts, selections, interpretations, a canary |
| `development` | `read_only` | deployments with readback, recovery drills, no repeated write |
| `security` | `development` | recall with counted critical misses, false positives, cited findings, adjudication |
| `supervised_production` | `security` | approved transactions, recoveries, refusals, the owner's canary |
| `bounded_autonomy` | `supervised_production` | two separate shadow windows, scope, halt and recovery drills, cost caps |

A phase is complete when all of this holds. Otherwise the phase and everything after it is open.

| Rule | Reason code |
| --- | --- |
| There is one record for the phase, and it is not withdrawn | `no_record`, `several_records`, `withdrawn` |
| It names the same candidate, project, environment and criteria as the question | `other_...` |
| Somebody still trusts the commit of the code that judged | `evaluator_not_trusted` |
| It is valid now, and its evidence is not from the future | `outside_validity`, `evidence_from_the_future` |
| `after` is the digest of the accepted record before it | `predecessor_missing_or_changed` |
| Its work began after that acceptance | `began_before_predecessor_was_accepted` |
| Every requirement is met by live evidence | `requirement_mock_only`, `requirement_failed`, `requirement_not_run`, ... |
| The host has independently authenticated an acceptance from a human who produced none of the evidence. It matches this record, follows the evidence and remains valid | `review_none`, `review_unusable` |
| Nobody rejected it | `review_rejected` |
| The two shadow windows share no cases, no time and no source | `windows_...` |

So a change of one evidence digest changes the digest of its record. The review and the next phase then rest on something
else, and both end. A withdrawal has the same effect.

A document that does not parse stops the whole answer with `unreadable_record`, because it could be a rejection.

Each phase shows its measured scores, missing inputs, review and cumulative completion. Its `until` includes the earliest expiry in the completed prefix.

The host supplies `trustedReviews` to `advance` from its independent review register. `reviewDigest` identifies an exact review, including the record digest, reviewer, decision and review times. A review embedded in a submitted document contributes no acceptance by itself. A withdrawn review digest removes that acceptance. Only an authenticated reviewer handoff can populate this register. The offline fixtures use their own test-only register.

`connector_receipt` takes the expected project and criteria as arguments and compares them. A receipt begins at the moment
the report was made (`asked`) and ends no later than the `until` of every phase that it needs. An otherwise eligible report needs `verified_report_digest` from the host's trusted evaluator output register. Use `qualification_report_digest` when the trusted evaluator publishes the report. An absent digest yields `report_unverified` and a different digest yields `report_changed`. Hashing an incoming file and passing its own digest adds no provenance.

## Old and new forms

| Form | Still good for |
| --- | --- |
| `evaluate()` in `gates.ts`, for one gate | Diagnosis. It says nothing about the phases before |
| Its evidence digest | Unchanged, so an old review can still be checked. It does not tell an uncounted miss from zero |
| A review of that digest | History only. It names no candidate, project or end, so it cannot complete a phase |
| `gates` in a report of `report.ts` | Diagnosis. `connector_receipt` reads `phases` instead, and says `phases_absent` without them |

`evaluate()` is stricter than before: an unknown kind of integration, an empty source or name, a count that is not a whole
number, and critical misses that nobody counted no longer pass.

Names are compared in one spelling in both languages. `evaluation/phases.json` holds invented cases that TypeScript makes
and Python reads.

## For the owners

These choices follow the text of #48 as closely as this session could. A person should confirm them.

- The candidate has the same digest in all phases. A rebuilt candidate starts again.
- One rejection stops a phase until its record is replaced.
- Work for a phase counts only from the day on which the phase before was accepted.
