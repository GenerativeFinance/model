# Shadow action and incident review

Refs #78, #84 and #126. Model base `59b3665228520b40cd794d520a2095be311fb071`. [PR #291](https://github.com/GenerativeFinance/model/pull/291) covers correlation with serving deployment revisions and durable patrol publication. This change uses those same case and receipt interfaces.

## Configure a shadow observer

1. Use the existing scoped observer and `Patrol` to collect health, deployment, cost and incident evidence. Give the incident-driven `Engine` the same `CaseRegister`, and supply the trusted maintenance calendar on the host. A window is `[from, until)` in UTC milliseconds, scoped to the current authority digest and an exact target or the full scope. An unreadable calendar holds the action and asks for an operator. Observation and case reporting continue during maintenance.
2. Carry the open case fingerprint and evidence digest in `ActionRequest.incident`. A foreign, closed, changed, future-dated or insufficient case cannot support an action. The action must expire within one observation interval of the evidence. The engine repeats the check after gathering preconditions and acquiring its lease, before a shadow decision is written. For scheduled non-incident jobs the existing runbook preconditions still apply.
3. Keep the existing default-deny runbook list. Grouping and one read-only inventory retry are its only entries. Shadow checks the current shared approval, call and cost limits without charging actual usage. A `would_run` receipt counts toward the existing per-target cooldown and daily count. It records the operator decision reference, scope, runbook revision, case evidence, check times, expected maximum calls, verification, compensation and owner. A shadow preview is a point-in-time comparison with the actual budget. It does not reserve projected spending across competing targets.
4. Take the sanitized GitHub draft and its structured handoff from the existing supervised rehearsal. Verify the case against that exact scoped snapshot, then compare the evidence, baseline, plan and draft digests. A proposed repair requires a matching independent code review, CI and a separate human execution decision. The verification procedure reproduces the symptom, validates the change, compares complete before/after windows and checks that no other service changed. For an evidence-limited case, the handoff carries the next confirming observations. Use the existing case key when looking for duplicates. A recurrence needs current evidence and a new review. The handoff has draft authority only.

The GeFi guard requires fresh integer usage, scoped caps and an owner-approved budget. Its production monthly ceiling is still an owner decision. The mock budget is local and makes no claim about that ceiling or Cloudflare prices. [Pinned GeFi limits](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/LIMITS.md#L7-L18) · [Run-or-halt contract](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/LIMITS.md#L46-L64)

## Reproduce the offline evidence

Run from `connectors/cloudflare` with the locked dependencies and Node 22.24.0.

```bash
npm ci --ignore-scripts
node --test --test-concurrency=1 tests/E/{automation,cost,incident,patrol,windows,ops-windows}.test.ts
node tests/E/shadow-replay.ts
npm run check
```

The replay driver repeats each committed window from clean state and compares dataset and result digests. Windows 1 and 2 cover quiet traffic, missing signals, competing signals, cost and deployment attribution. Windows 5 and 6 use the durable observer, including restarts and recurring failures. Duplicated and noisy alerts remain subject to the existing case and escalation cooldowns. The fixtures and evaluator are repository-owned synthetic evidence. The driver reports measured local elapsed time separately from the replay identity.

| Window | Scenarios per pass | Agreement or detection | Elapsed first / replay |
| --- | ---: | --- | ---: |
| Incident 1 | 66 | 63 / 63 faults detected | 16.40 / 9.58 s |
| Incident 2 | 66 | 63 / 63 faults detected | 10.89 / 6.69 s |
| Durable patrol 5 | 72 | 72 / 72 matched labels over 264 rounds | 18.41 / 10.47 s |
| Durable patrol 6 | 72 | 72 / 72 matched labels over 264 rounds | 12.82 / 19.45 s |

All four replays produced identical normalized results. Across both incident windows, the evaluator matched 114 of 114 nameable causes, abstained in all 12 evidence-limited scenarios and opened zero cases in 18 quiet worlds. Durable patrol recorded zero effects in either pass. The timings are wall clock on a shared runner while other checks were active.

The four new regression cases exercise a shared budget with no shadow debit, an active or unavailable maintenance calendar, a calendar change after the start receipt, replaced or withdrawn incident evidence, and a draft pinned to its independent verification procedure. Each case fails at the relevant check on the model base when run with the candidate tests.

## Review and rollback

An independent reviewer should reproduce both incident and durable windows, inspect adverse receipts, and check that all decisions with missing data remain limited to observation or a local draft. Product billing and analytics entitlement, an independently managed maintenance calendar, a private approved state store and independent qualification are open. There is no GitHub writer in the shadow workflow. Production operations still require the cumulative phase gates and separate human authorization. [Qualification gates](https://github.com/GenerativeFinance/model/issues/48) · [Shadow allowance](https://github.com/GenerativeFinance/model/issues/84)

If the change must be reverted, pause the observer first and retain its receipts, halt and budget memory. Earlier receipt readers accept additional digest-bound fields. Recompute case evidence and obtain a fresh decision before restarting the earlier code, which does not check the new review controls.
