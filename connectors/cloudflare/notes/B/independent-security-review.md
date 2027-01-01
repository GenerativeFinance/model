# Cloudflare security regression review

Refs #62, #63, #64 and #70. The tests use an in-memory credential vault, a simulated provider, a local SQLite ledger and a temporary receipt signer. Independent human review is pending. The product identity contract was checked read-only at `a81d26931d59006789e1157a0260df00c39da205`. [GeFi identity requirements](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/IDENTITIES.md#L9-L47)

## Evidence to replay

From `connectors/cloudflare` on Node 22.24.0:

```sh
npm ci --ignore-scripts
node --test tests/B/{independent-security,posture,posture-evidence,credentials,archive,gate,inventory}.test.ts
node tests/B/security-posture-matrix.ts
```

| Check | Expected evidence |
|---|---|
| Credential lifetime and project withdrawal | A permitted read succeeds. At credential expiry the next read returns `credential_inactive`. After profile withdrawal the decision returns `profile_revoked`. Neither refusal increases the provider call or credential revalidation count. |
| Mixed ownership | A second project's opaque Access resource reference is rejected with `resource_unknown`, even when the profiles share an account and zone. |
| Approval lifecycle and audit | A simulated operation records one admitted, dispatched and finished attempt. A fresh request using the consumed approval is denied with zero additional provider work. Withdrawal blocks further requests while the old receipt remains verifiable against the trusted later head. Verification against an older valid export that lacks the attempt fails. Check the exported text for synthetic secret markers and raw provider IDs. |
| Posture under partial visibility | Confirmed WAF, Access and TLS findings remain reportable where the relevant observations are unambiguous. Conflicting WAF slots and competing views of an Access application produce partial coverage. A protected application with no policy evidence produces an unknown judgment. Confirmed deny-all can pass. |
| Remediation review | Rebuild stored review material against the exact authenticated project, environment and current evidence. Changed instructions or evidence fail integrity checks. Halt invalidates the earlier epoch, including when the same profile becomes active again. Expired snapshots remain stale when an older request timestamp is supplied. |

A conflict in a WAF slot uses the tuple of resource reference, level, phase and position. Access comparisons use the resource reference and host. Competing policy positions inside one application leave its policy checks unknown, while a separately observed session setting can still support a finding. Snapshot digests retain the original observations. WAF and Access rule revisions were incremented so older evidence cannot be treated as an affirmative check under the updated rules.

`reviewProposal` returns the `gefi.cloudflare.posture-review.v1` review document. It identifies the exact resource and finding, observation, expected policy and assessment digests, active profile digest, ledger epoch and earliest evidence or profile expiry. `review_digest` covers the full review body, including instructions, prerequisites and verification. `verifyReviewProposal` rebuilds the body using current authority and host-supplied evidence. The review remains advisory and a change requires the separate plan and human approval path. DNS exposure and Worker preview settings use the existing exact-update allowlist. WAF, Access and TLS findings stay in the manual investigation workflow.

## Synthetic baseline and candidate

The driver uses the same 21 cases per revision, with seven per family and an expected six clean verdicts, six with findings and nine unknowns. Run the same driver against a detached checkout of base `c4a217ed5103f66dc2de88c4fdc9a09e3f38c788` by copying only `tests/B/security-posture-matrix.ts` there and running the same command. Three alternating local runs per revision yielded these results. Each performance run measured 210 in-process calls through assessment, evidence availability and final classification. Timings are medians of the three per-run percentiles.

| Metric | Base | Candidate |
|---|---:|---:|
| Correct classification | 17 / 21 | 21 / 21 |
| Findings on labelled clean or unknown cases | 2 / 15 (13.3%) | 0 / 15 |
| Clean verdicts on labelled finding or unknown cases | 2 / 15 (13.3%) | 0 / 15 |
| Labelled unknowns reported as unknown | 5 / 9 | 9 / 9 |
| WAF, Access, TLS correct | 5/7, 5/7, 7/7 | 7/7, 7/7, 7/7 |
| p50 assessment latency | 3.462 ms | 3.359 ms |
| p95 assessment latency | 7.076 ms | 4.692 ms |

The fixtures were labelled by the change author. These rates describe the regression catalogue. The latency runs used a shared Linux host and vary across runs. They establish neither a scaling limit nor an operational latency target.

## Independent review and rollback

Use the exact PR head and repeat the commands from a fresh worktree. Check #63 for authorization immediately before dispatch and the durable zero-work refusal guarantees. Check #64 for one terminal outcome or an explicit interruption, the source of the trusted checkpoint, receipt replay and the redaction boundary. Review live permission narrowing, rotation and audit retention separately with an approved credential vault, approved Cloudflare access and an independently retained audit anchor. Those checks and human acceptance are pending.

A revert changes the WAF and Access rule revisions and removes the authority fields from generated review material. Regenerate affected assessments and review documents after rollback.
