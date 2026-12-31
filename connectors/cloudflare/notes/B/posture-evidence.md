# Cloudflare posture evidence and independent review

Refs #52, #70 and #119. The assessment uses host-verified inventory and profile-scoped, opaque resource references. The read-only product reference for permission scope, default denial and Access requirements is [GeFi at `a81d26931d59006789e1157a0260df00c39da205`](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/IDENTITIES.md#L9-L47).

## Evidence and operator handoff

| Area | Evidence used for assessment | Cases requiring further observation |
|---|---|---|
| Credential permissions | Profile-scoped token permission groups, policy allowlist and observed expiration | Unverified permission metadata or credential lifetime |
| TLS | Scoped zone settings and observed protocol versions | Missing zones or conflicting settings. Certificate lifetime and settings unavailable to inventory remain unknown. |
| Access and WAF | Observed app and policy records, account enforcement settings, scoped DNS paths and WAF controls | Duplicate Access precedence, unresolved WAF skip effects, missing controls data or an unobserved account flag |
| Exposed infrastructure | Worker settings, bucket endpoints and scoped public DNS records | Missing expected Workers or buckets and unobserved endpoint settings |
| Configuration drift | Reviewed observations with the same profile revision, approved policy and rule versions | A stale, reordered or incompatible observation cannot confirm a repeated finding. Review a new baseline when the rules or authority change. |

An observed problem still produces a finding when surrounding coverage is incomplete. A clean conclusion requires a complete assessment, the current rule set, and no unknown evidence. Exceptions require a reviewer named in the host policy and apply only to the exact resource and rule. Find the missing inputs in the structured `unavailable` list or the `cf_assess` coverage gaps before relying on the result.

The host can call `reviewProposal` with an authenticated caller, live authority and a current assessment. It requires a matching assessment digest, finding and exact resource in a writable scope. For currently supported updates, it returns the reviewed advisory proposal and a requirement for separate human approval. The supported updates are DNS proxying and known Worker endpoint toggles. Access session duration needs manual review because the effective value may come from an attached policy. Other advice, incomplete or expired evidence, substituted references and scope-wide fallback references also require manual review. This handoff has no provider operation. Use the existing plan and approval workflow for any separately authorized change.

## Repeat the offline evaluation

Run in `connectors/cloudflare` with Node 22 and lockfile dependencies.

```bash
npm ci --ignore-scripts
node tests/B/posture-evaluation.ts
node --test tests/B/{posture-evidence,posture-evaluation,posture,inventory,parity}.test.ts
npm run check
```

Run `connectors/cloudflare/evaluation/python.sh` from the repository root. To compare with the baseline, copy the same `posture-evaluation.ts` driver into `tests/B/` in a detached worktree at `59b3665228520b40cd794d520a2095be311fb071`, install its lockfile dependencies, and run the driver there. Use the same Node build and alternate baseline and candidate runs on the same host. The driver labels all results `mock` with `author_fixtures`.

The 180 authored cases include ten variations each of finding, clean and unknown for each of six rule families. A correct finding must match the expected rule and exact resource. A false positive is a finding on a clean or unknown case. A false clean is any clean verdict on a finding or unknown case. Timing is per case, including assessment and output serialization, on a Linux x86-64 Cloud VM with Node 22.24.0. The latency values are medians of the respective percentiles across three alternating runs.

| Measure | Baseline | Updated |
|---|---:|---:|
| Correct verdicts | 155 / 180 (86.1%) | 180 / 180 (100%) |
| Correct findings with exact resource | 50 / 60 | 60 / 60 |
| Correct unknowns | 45 / 60 | 60 / 60 |
| False positives | 0 / 120 | 0 / 120 |
| False-clean verdicts | 25 / 120 | 0 / 120 |
| Serialized output across all cases | 1,258,025 bytes | 1,265,329 bytes |
| Median p50 | 2.558 ms | 2.501 ms |
| Median p95 | 6.041 ms | 5.856 ms |

The baseline missed ten expired credentials and mislabeled fifteen incomplete cases as clean. Per-run p95 ranged from 4.606 to 7.444 ms on baseline and 4.372 to 13.963 ms on the candidate. Treat the timing as a reproducible local measurement with noise. The authored variants measure regression coverage. Independent labels, provider data and operational thresholds remain pending.

## Independent-review checklist

- Record the exact connector commit, policy digest, profile revision, scope, rule versions, fixture digest and runtime. Re-run the parity and offline checks on that commit.
- Have a reviewer who did not author the rules label at least 50 positive and 50 negative held-out cases. Include an explicit unknown set and cases with incomplete provider data, revocation, expired observations, foreign references and competing evidence. Freeze labels and thresholds before evaluating the candidate.
- Report finding recall, false-positive rate, unknown rate, exact resource attribution and critical misses per rule family. Apply #52's phase 3 targets of at least 95% recall, at most 5% false positives and zero missed critical findings. Reject any falsely clean incomplete assessment. Report sample sizes and uncertainty for each rate.
- Verify that blind spots remain unknown in both canonical and MCP representations. Include real provider visibility limits under the approved scope when separately authorized.
- Verify that an advisory handoff cannot perform a provider operation. Exercise read-only and revoked scopes, stale observations and substituted resources. Require an independently reviewed plan, exact approval and a compatible rollback before any authorized remediation.
- Record live account, vault and provider evidence as pending until an authorized operator supplies it. Preserve raw credentials, provider artifacts and private data outside GitHub.
