# Cloudflare connector: handbook

The connector gives an agent 18 typed tools for Cloudflare. It is **offline only**. Every answer comes from a simulator
and says `integration: "mock"`. There is no login, no token and no way to reach a real account.

| Page | Content |
| --- | --- |
| [setup.md](setup.md) | Install, start the offline server, connect Claude Code, Codex, a local model or Python |
| [tools.md](tools.md) | One card per tool, with a good and a refused call. Generated and run |
| [permissions.md](permissions.md) | Who may do what, account isolation, and which deployment owns which target |
| [releases.md](releases.md) | Versions, deprecation, upgrade, downgrade and rollback |
| [decisions.md](decisions.md) | Five separate decisions: engineering, connector, finance, review and release. What a marketplace may show |
| [evidence.md](evidence.md) | What a green run shows, how to test one commit or several together, and how to read the report |
| [phases.md](phases.md) | How far a candidate has come through the five phases of #48, and what old reviews are still good for |
| [scientific-review.md](scientific-review.md) | For the owner, the custodian and the reviewer of a financial specialist |
| [http-transport.md](http-transport.md) | Specification of an optional HTTP transport. Not implemented |
| [Runbooks](../runbooks/README.md) | What to do when something goes wrong |

## What works today

| Tools | State |
| --- | --- |
| `cf_capabilities`, `cf_verify_identity`, `cf_list`, `cf_inspect`, `cf_search`, `cf_metrics`, `cf_events` | Work over the simulator, also in the offline server |
| `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`, `cf_rollback`, `cf_job` | Work over the simulator with the real policy and handlers. The host has to supply a plan store, an inventory and signed approvals. The offline server has none, so it does not list them |
| `cf_worker_source` | Works over the simulator for a caller with capability S. Each Worker needs its own approval, and the host has to switch the operation on |
| `cf_health`, `cf_cost`, `cf_incident` | Handler present. `cf_health` refuses until a host supplies checks. `cf_incident` is offered only by a host that keeps drafts. `cf_cost` is never offered |
| `cf_assess` | Works over the simulator for a host that stores a scan and what the owner expects. What the scan did not read is reported as not assessed. The offline server has no such store, so it does not list the tool |

A tool without a handler, or without a capability of the caller, is not listed to the client.
