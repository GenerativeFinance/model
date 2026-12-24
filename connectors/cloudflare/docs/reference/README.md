# Cloudflare connector: handbook

The connector gives an agent 18 typed tools for Cloudflare. It is **offline only**. Every answer comes from a simulator
and says `integration: "mock"`. There is no login, no token and no way to reach a real account.

| Page | Content |
| --- | --- |
| [setup.md](setup.md) | Install, start the offline server, connect Claude Code, Codex, a local model or Python |
| [tools.md](tools.md) | One card per tool, with a good and a refused call. Generated and run |
| [permissions.md](permissions.md) | Who may do what, account isolation, and which deployment owns which target |
| [releases.md](releases.md) | Versions, deprecation, upgrade, downgrade and rollback |
| [http-transport.md](http-transport.md) | Specification of an optional HTTP transport. Not implemented |
| [Runbooks](../runbooks/README.md) | What to do when something goes wrong |

## What works today

| Tools | State |
| --- | --- |
| `cf_capabilities`, `cf_verify_identity`, `cf_list`, `cf_inspect` | Work over the simulator |
| `cf_metrics`, `cf_events`, `cf_health` | Work when the host adds Session E's handlers. The offline server does not |
| `cf_cost`, `cf_incident` | Handler present. Refuse until a host supplies rates or drafts |
| `cf_search`, `cf_worker_source`, `cf_assess`, `cf_plan`, `cf_validate`, `cf_apply`, `cf_deploy`, `cf_rollback`, `cf_job` | No handler behind the connector yet |

A tool without a handler, or without a capability of the caller, is not listed to the client.
