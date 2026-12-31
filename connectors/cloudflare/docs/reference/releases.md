# Versions, upgrade and downgrade

## What has a version

| Part | Where | Changes when |
| --- | --- | --- |
| Tool contract | `version` in every request, `contract` in every result | A field changes its meaning, or something is removed |
| Operation register | `source.registry` in every result | Any reviewed provider operation changes |
| Provider API | `source.apiVersion` | The pinned API version moves |
| Package | `package.json` and `package-lock.json` | Any release |
| MCP | `protocolVersion` at the start of a session | The server supports a newer protocol |

## Rules

- A new optional field, tool or error reason keeps the contract version. Clients must accept an unknown `error.reason` and act on `error.code`.
- A removed or renamed field, a stricter input or a changed meaning needs a new contract version.
- A version that will go away is named in the tool's description and works for at least 90 days and one release longer. **Proposed:** an owner has to confirm the period.
- A security fix may end a version at once. The answer is then `unsupported_version`, never a guess.

## Pin what you use

Consumers pin the full commit SHA of this repository and the lock file. They compare `source.registry` with the digest they
reviewed, and stop when it differs. Nothing here is published to a registry.

## Upgrade

1. Read the difference of `contracts/v1/generated/` and of [tools.md](tools.md) between the two commits.
2. Install the new commit in a new folder. Leave the old one in place.
3. Run `npm run check`, then the integration check:

   ```bash
   python3 -I evaluation/integrate.py --revision FULL_COMMIT --tooling FOLDER_WITH_NODE_MODULES --python ../../.venv/bin/python
   ```

4. Compare the scorecards of both commits with `node evaluation/report.ts --subject=core --baseline=evaluation/baseline.json`.
   `--subject=stack` measures policy, handlers and MCP server together. It takes about half a minute.
5. Run the [installed-file rehearsal](setup.md#verify-the-installed-files) on each supported commit. Check the packed
   SDK and schema exports, discovery, controller version refusal and a fresh-session read after interruption. A source
   checkout can pass while a packaged entry is broken. Use the artifact and lock digests to identify what was exercised.
6. Change the client's path to the new folder and start a new session. Cursors, plans and approvals of the old one end.

## Downgrade

Point the client back to the old folder and start a new session. Two things can stop it:

- The ledger was written by a newer schema. Do not open it with the old code. Restore the backup from before the upgrade
  with [this runbook](../runbooks/recover-audit-evidence.md).
- A plan or approval names the new register. Make both again.

## Remove

Delete the client's server entry and the folder. The offline server keeps nothing on disk and has no cloud resource.
