# Cloudflare defensive assessment and regression checks

Refs #62, #63, #64, #70, #119 and #120. This workflow uses a synthetic vault, provider responses, inventory and audit records.
It produces `integration: mock` evidence. A live host, vault, account and independent review remain separate qualification gates.

The reviewed profile still defines project, environment, account, zone and credential-role boundaries. Credential leases recheck expiry, grant freshness and local withdrawal after asynchronous work. Admission also checks the provider's effective grant expiry. Unknown or partial discovery does not refresh grant evidence. Keep the existing token until local policy requires withdrawal or its last verified grant ages out. If a replacement fails validation, correct the scoped grant record and have an operator authorize a new rotation.

An incomplete upload or readback does not establish an effect, even when its bytes happen to contain valid JSON with a success envelope. The policy observer checks status, media type, length for unencoded responses and UTF-8 before interpreting the result. For an ambiguous change, keep the attempt's audit record, pause further changes to the resource, and reconcile with a fresh authorized read or an operator decision. Existing signed audit exports and receipts remain the verification inputs for the audit tests.

## Interpret a finding

| Observation | Expected operator action |
| --- | --- |
| DNS record exposes the origin | Confirm the hostname is intended to be proxied and compare it with permitted DNS-only names. Prepare a scoped proposal, then repeat the same rule after an independently authorized change. |
| WAF managed phase is disabled, or rule scope is unreadable | For a confirmed finding, verify phase, host coverage and skip order on the exact zone. If the evidence is partial or ambiguous, obtain the missing reads before attributing drift. |
| Access allows an overbroad audience | Verify which policies apply and their ordering on the affected application. Bring a proposal with the intended identity requirements and a rollback plan to the application owner. |
| TLS minimum is below policy, or configuration is missing | Check client compatibility and the approved minimum before drafting a setting change. An unread setting stays unknown. |
| A previously reported finding has disappeared | Require a fresh comparable assessment with affirmative evidence for that same subject and rule. Removal from the observed set alone leaves it unverified. |

The existing author-labelled cases in `tests/B/posture.cases.ts` cover WAF, Access, DNS and TLS. The assessment emits a judgment for each rule, coverage, evidence digests, findings and remediation prerequisites. A proposal digest now includes the policy, profile and observation. It is an identifier for review, and any change still needs a separate plan and human authorization. Re-assess archived inputs with the current evaluator to get the new affirmative evidence. The inventory parity test remains the cross-consumer comparison. The converter refuses a dev profile mapped to a prod zone, or any zone map beyond its assigned scope.

## Repeat at one revision

From `connectors/cloudflare` in a committed, clean checkout installed with `npm ci --ignore-scripts`:

```sh
node tests/B/defensive-matrix.ts /path/outside/checkout/matrix-state 3
node tests/B/defensive-matrix.ts /path/outside/checkout/matrix-state
```

The first call deliberately stops after three suites and returns 1 for an incomplete matrix. The second continues with the remaining suites. To reproduce a clean run, use another state directory at the same commit. The runner records only test counts, outcomes, timings and revision metadata, with atomic checkpoints and the existing sealed-file format. On restart it reuses passing suites, retries other outcomes, and refuses edited or foreign checkpoints. It runs the existing regression tests on unchanged code. It does not substitute for the separate safeguards analysis or independent review.

Linux RSS sampling now keeps the sampled process's own RSS when `/proc/<pid>/task/<pid>/children` is unavailable. On such hosts the observation is a lower bound for process-tree memory. A missing process sample remains unknown.
