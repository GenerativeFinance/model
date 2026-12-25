# One contract for a change

Status: proposed, for issues #45, #58 to #61, #79 and #80. Sessions B and D have to agree. The code is `contracts/v1/change.ts`.

## Names

| Meaning | One representation | Before |
| --- | --- | --- |
| Resource | `resourceKeyOf(binding)`, equal to B's `resourceKey` | B's digest, D's own names, handles |
| Kind | The connector's kinds. `canonicalKind` translates B's short names (`d1`, `r2`, `kv`, `ruleset`) and parts such as `queue_consumer` | Three lists |
| Owner | `project` and `environment` of the plan, checked against the host's context and the resource | The same |
| Operation | `operation` is the policy's verb. Each step names its registered provider operation | Verb only |
| Provider request | `request_digest` over operation, handle, query and body digest | Not approved exactly |
| Expected state | `expected_state_digest` of each step, equal to D's `servingDigest` | One digest for the whole plan |
| Approved body | `body_digest`. Versions that do not exist yet are called `artifact:<artifact digest>` | Digest at sending time only |
| Artifact | `artifact_digest`, equal to `bundleDigest` of `cf_deploy` | The same |
| Approval | `approvalRef`, for one plan digest and one Worker | The same |
| Step | `id` and place in the plan. `PendingChange.step` gives it to policy | None |
| Recovery evidence | `gefi.cloudflare.recovery-evidence.v1`, in the journal's outcome record | D's receipts |

`gefi.cloudflare.plan.v1` is unchanged. `plan.v2` has the same fields plus `base_version` and `steps`. A reader that knows only
version 1 refuses version 2 by its name.

## Steps

```text
upload_version  (deploy_version  readback  verify_health) x 1..6  [rollback_version  readback]
```

- Only development. Only one Worker. No other order is a valid plan, and each state must follow from the one before.
- The connector runs the steps. A handler says "next" and gives the upload body. `gateway.mutate` is refused for such a plan.
- Before each change the connector reads which versions serve and compares that with the approved state. It then rebuilds the
  request, compares its digest, and asks `PolicyPort.beforeChange` with the step.
- Before the upload the newest version must be the one that serves, because `bindings_inherit=strict` takes bindings from the
  newest upload and not from the deployed version.
- After a failed readback or health check only the rollback can run, and only from the state that this release reached. If
  somebody else deployed in between, it is refused.
- After an unclear answer nothing more is sent. The result is `mutation_outcome_unknown`, and a person has to look.
- `compatibility_digest` stands for evidence that the earlier version still fits. The connector carries it and cannot judge it.
- Going back never restores data: `data_restored` is always `false`.

## What the others have to do

| Session | Change |
| --- | --- |
| B | Read `plan.v2` with `ReleasePlan`. In `beforeChange` compare `step.expectedStateDigest`, `step.requestDigest` and `bodyDigest` with the signed plan, and accept each step once. Until then B refuses version 2 |
| D | Build plans with `buildReleasePlan` and call `scope.release.run` instead of `gateway.mutate`. Provide `HealthPort` |
| F | Nothing. The simulator on `cf/w4-f-system-qualification` (`fcaeece`) runs these steps, forward and back |

A separate `cf_rollback` after the release has ended still needs its own plan and approval. It is not part of this contract.
