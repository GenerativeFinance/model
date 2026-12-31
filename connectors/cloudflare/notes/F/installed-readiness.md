# Installed connector readiness

Refs #79, #80, #82, #83, #85, #130 and #131. Model base `59b3665228520b40cd794d520a2095be311fb071`. [PR #293](https://github.com/GenerativeFinance/model/pull/293) covers structured Python error text, opaque artifact handles and exact hosted-main CI ingestion. The installed rehearsal uses the existing bridge and the published package exports.

## Reproduce the checks

Use the repository's locked Node and Python prerequisites and run from `connectors/cloudflare`.

```bash
python3 evaluation/installed.py --revision "$(git rev-parse HEAD)"
node evaluation/report.ts --subject=stack --revision="$(git rev-parse HEAD)"
node docs/reference/generate.ts --check
node docs/runbooks/drill.ts
npm run check
```

The first command starts from a Git archive, a temporary npm package, a production dependency tree from the original lock, and a fresh Python virtual environment with the built wheel. It tests the public SDK and schema exports and both supported MCP protocol revisions. It compares discovery, a four-call transcript and the typed Python controller result against the source server. The child process gets an empty environment and the offline server blocks network functions. The test stops only its own child, then compares discovery and reads again in a fresh session. The package supports this stdio path. The source and test transports cover HTTP separately.

The second command prints five cumulative phase rows. Each row gives the predecessor, requirement thresholds, mock counts, missing observations, and independent review and qualification status. A successful local rehearsal or hosted build gives no live qualification credit. Use the existing [CI evidence procedure](../../docs/reference/evidence.md) to compare the exact main commit, workflow event and attempt with the candidate run separately.

## Product and authority boundaries

Read-only validation of the GeFi pin `a81d26931d59006789e1157a0260df00c39da205` used the isolation, identity and limits validators and seven pinned Wrangler configurations. Attribution verified for all three checks. Those contracts describe reviewable definitions and an owner-approved budget. They do not provision resources. [GeFi intelligence definitions](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/README.md#L3-L22)

The offline server advertises no mutation tools or incident publisher. A separately authorized read-only canary, isolated deployment lab, independent security labels and adjudication, owner transaction and canary evidence, and two independent bounded shadow windows remain necessary. Scripted replay supplies no qualified MLX model, real service, hosted billing evidence, or independent approval. An operator must independently rehearse the recovery runbook before relying on it.

## Roll back

Stop the offline child and restart discovery against the previously pinned installation. Keep old artifacts and locks for comparison. If a separate authorized operation might have run, hold it and reconcile the original job before changing the client or considering a retry. [Interrupted MCP session](../../docs/runbooks/interrupted-client.md)
