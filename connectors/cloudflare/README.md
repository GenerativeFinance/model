# Cloudflare connector

A TypeScript SDK that gives GeFi's engineering agents 18 typed Cloudflare tools instead of an open API client. It is
**offline only**: a transport that says it is live is refused, no credential is included, and every result says
`integration: "mock"`. Nothing here is qualified for real use.

```ts
import { createConnector, createHostContext } from "@generativefinance/cloudflare-connector";

const { invoke } = createConnector();
const result = await invoke(context, { tool: "cf_inspect", input }, ports);
```

- `context` is made by host code with `createHostContext` after it has authenticated the caller. An object that came from
  JSON, or a copy, is refused.
- `request` holds only `tool` and `input`. An identity, credential or approval decision in it is refused as an extra field.
- `ports` are the parts other sessions supply: policy, journal, redactor, budget, replay ledger, credentials, transport and
  tool handlers. Without them every call is refused.

For tests, `@generativefinance/cloudflare-connector/testing` has the common fixture and in-memory ports.

| Directory | Content |
| --- | --- |
| `contracts/v1` | Tools, envelope, errors, host context, ports, GeFi mapping. `generated/` holds the JSON Schemas |
| `registry` | The 85 reviewed operations, six entries for other protocols, the tuple table and drift detection |
| `transport` | `invoke`, the gateway, limits, cursors and the five provider adapters |
| `architecture` | [Decision and diagrams](architecture/decision.md) and the [GeFi mapping](architecture/gefi-mapping.md) |

```bash
npm ci
npm run check
```
