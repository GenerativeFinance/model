# Permissions and ownership

## Capabilities

The host gives capabilities to a caller. A call cannot ask for one.

| Letter | Allows | Approval by a person |
| --- | --- | --- |
| R | Read names, settings and measurements | no |
| S | Read sensitive views: identity, events, object names, schemas, bills | no, but the profile must allow it |
| P | Prepare and check a plan, draft an incident | no |
| D | Change something in development | yes, for exactly this plan |
| H | Change a protected target, roll back, stop a job | yes, for exactly this plan |
| X | Delete | yes, for exactly this plan |

H also covers D, and X covers both. R, S and P cover only themselves.

## Account isolation

```mermaid
flowchart TB
  subgraph host[Host process]
    P1[Signed profile, project one]
    P2[Signed profile, project two]
    C1[Context one: handles, capabilities, lease]
    C2[Context two: handles, capabilities, lease]
    V[(Vault: one handle per project, environment and role)]
  end
  A1[Agent one] -->|tool and handles only| C1
  A2[Agent two] -->|tool and handles only| C2
  P1 --> C1
  P2 --> C2
  C1 -->|own credential| V
  C2 -->|own credential| V
  C1 -->|account one only| CF1[(Account one)]
  C2 -->|account two only| CF2[(Account two)]
  C1 -. refused: resource_not_assigned .-> CF2
```

- An agent never sees an account ID, a zone ID or a token. It sees handles that work only in its own context.
- A foreign handle and an invented one give the same answer.
- Two projects may both own a Worker called `worker-a`. Only the account tells them apart, so a name is never enough.
- There is no fallback: no other profile, no environment variable, no global key.

## Who owns a deployment

Choose the owner before you plan a change. A general account guide does not know it, and can point to the wrong target.

```mermaid
flowchart TD
  Q[Which configuration describes the target?] --> S{Is it in the profile?}
  S -->|no| Stop[Stop and ask the project owner]
  S -->|yes| K{Kind}
  K -->|pages_project| Pages[Pages: its own build and deployment list. Not reached by cf_deploy]
  K -->|worker| M{Manager}
  M -->|this connector| W[cf_plan, then cf_deploy with approval]
  M -->|Wrangler, Terraform or Pulumi elsewhere| Other[Refused as other_owner. That tool's owner changes it]
```

| | Pages project | Worker |
| --- | --- | --- |
| Kind | `pages_project` | `worker` |
| Configuration | The project's own build settings | A Wrangler configuration, one section per environment |
| Read deployments | `cf_inspect`, view `deployments` | `cf_inspect`, view `deployments` or `versions` |
| Change through this connector | none | `cf_deploy` and `cf_rollback` |

GeFi's product repository defines Pages, a platform Worker and the intelligence Workers in separate places. Their
accounts and owners are **not** recorded here, because only the owner's signed profile may say it.

## Every refusal is recorded

The answer's `auditId` leads to the record. It holds digests and handles, never arguments, provider text or credentials.
