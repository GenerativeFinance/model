# One contract for a change

Status: in use by sessions A, B and D, for issues #45, #58 to #61, #79 and #80. Needs a human review.

The plan formats are session B's (`policy/documents.ts`), agreed with session D. `contracts/v1/change.ts` holds the same two
documents as schemas and the rules for names and digests. Tests compare it with the code of B and D wherever that code is present.

## Names

| Meaning | One representation |
| --- | --- |
| Resource | `resource_key`, computed by `resourceKeyOf` |
| Kind | The connector's kinds. `canonicalKind` translates B's short names (`d1`, `r2`, `kv`, `ruleset`) and parts such as `queue_consumer` |
| Owner | `project` and `environment` of the plan |
| Operation | `operation` is the policy's verb. Each step names its registered provider operation |
| Provider request | Operation, target and `body_digest` of the step. The connector builds the address from its registry |
| Expected state | `state_digest` of the step, for a Worker `servingDigest` |
| Approved body | `body_digest`: SHA-256 of the JSON text, with handles in place of provider identifiers |
| Version | `versionRefOf`, or `$step:n` for the version that step `n` uploads |
| Artifact | `artifact_digest`, equal to `bundleDigest` of `cf_deploy` |
| Approval | `approvalRef`, for one plan digest and so for one resource |
| Execution step | Place in `steps` |
| Recovery | `recovers` names the stopped release. The evidence is in session D's receipts and in `changes` of the journal's outcome record |

`plan.v1` has one state and no steps, and is unchanged. `plan.v2` has the same fields and adds `steps`, `release`, `version_ref` and
`recovers`. Every other name in this family is refused.

## A release

| Permitted step | How |
| --- | --- |
| Version upload | Step 0 of `cf_deploy`, with `bindings_inherit=strict` |
| Development deployment | One deployment step for each `cf_deploy` call, under the same approval |
| Readback | A read after the change, by session D's engine and by B's policy. It is no step of its own, because it changes nothing |
| Health check | Between two calls, by the host. Session D's engine does not go on without it |
| Rollback | A plan of its own for `cf_rollback`, with its own approval. It names a compatible version and the release that it repairs |

## Who checks what

1. Policy decides about the call and the plan. Then the connector checks for itself that tool, project, environment, resource,
   time and bundle fit the plan (`checkCall`).
2. Before a change is sent, policy compares it with the next step and records it. Then the connector checks for itself that it is
   a step of the plan, in the approved state and with the approved body (`stepOf`).

The connector's checks come second, so that policy hears of every attempt. Neither side relies on the other. Only policy knows
which steps have already run.

After a refusal by policy, scope or provider the same call sends nothing more. After an unclear answer the result is
`mutation_outcome_unknown`. The journal records each change that was sent with its step and outcome: `accepted`, `refused` or
`unknown`. Going back to an earlier version never restores data.
