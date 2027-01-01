# Offline setup

Everything here uses invented profiles. Do not enter a Cloudflare token anywhere: no step needs one.

## Install

You need Node 22.18 or newer. Python 3.11 or newer is needed only for the Python parts.

```bash
cd connectors/cloudflare
npm ci --ignore-scripts
```

## Verify the installed files

Use Python 3.12 and `uv` for the controller wheel. After the locked npm and `uv sync` dependencies have been cached,
run the following from `connectors/cloudflare`.

```bash
python3 evaluation/installed.py --revision "$(git rev-parse HEAD)"
```

The command archives the exact commit, builds and packs the connector, installs its production dependencies from the
original lock, and builds and installs the GeFi wheel in a separate consumer environment. It starts the packed stdio
entry at `dist/mcp/offline.js` from that environment, compares discovery and structured calls with the source entry,
checks both supported MCP protocol revisions and compares every advertised input and output schema with the installed
SDK exports. It checks a refused controller version, a truncated provider response, and a pending read during process
termination. A fresh session must discover the same tools and complete a read.
It prints JSON with artifact digests, lock digests, tool counts, outcomes, and local elapsed times. No model or Cloudflare
account is needed. A missing offline dependency cache stops the rehearsal before a result is printed.

## Start the offline server

The server speaks MCP over standard input and output. It takes no address, port or token.

```bash
env -i PATH="$PATH" node --no-warnings mcp/offline.ts
```

`env -i` starts it with an empty environment. If a variable looks like a credential, the server stops before it answers.
It also blocks every network function of the process.

| Option | Meaning |
| --- | --- |
| `--capabilities=R` | Only plain reads. The default is `R,S,P`. No option allows a change |
| `--scenario=throttling_storm` | Start with a provider fault. `simulator/fixtures.ts` lists the names |

## Claude Code

Copy [`clients/claude-code.mcp.json`](../../clients/claude-code.mcp.json) to `.mcp.json` in `connectors/cloudflare`, and
start Claude Code there. Or add the server by hand:

```bash
claude mcp add --scope local cloudflare-sim -- env -i PATH="$PATH" node --no-warnings mcp/offline.ts
```

## Codex

Copy [`clients/codex.config.toml`](../../clients/codex.config.toml) to `.codex/config.toml` in `connectors/cloudflare`.
Codex then asks a person before every call.

## A local model, for example with MLX

`LocalModelHost` in [`clients/cf_mcp.py`](../../clients/cf_mcp.py) turns model text into checked calls. You supply one
function that takes messages and returns text. It starts no model and downloads nothing.

```python
from shutil import which

from cf_mcp import Binding, LocalModelHost, McpClient

SERVER = [which("node"), "--no-warnings", "mcp/offline.ts"]


def generate(messages):  # replace with your local model
    return '{"name": "cf_list", "arguments": {"kind": "worker", "page": {"limit": 5}}}'


with McpClient(SERVER, {}) as client:
    host = LocalModelHost(client, Binding("demo-dev", "dev"), generate)
    print(host.run("Which Workers are there?")["data"]["resources"][0]["label"])
```

A wrong call is sent back to the model at most twice, and never for a tool that changes something.

`LocalAgent` in [`clients/local_agent.py`](../../clients/local_agent.py) runs a whole task in several steps. It takes a
function that proposes one structured call at a time, so the inference adapter of GeFi Model fits. It has limits for
steps, repairs and time, refuses every tool that the connector does not offer, and accepts only an answer that names the
calls it rests on. `cancel()` ends the run from another thread, and `McpClient.cancel` ends one call. It was tried with
scripted proposals only.

## Python and the engineering controller

```python
from shutil import which

from cf_mcp import Binding, McpClient

binding = Binding("demo-dev", "dev")
with McpClient([which("node"), "--no-warnings", "mcp/offline.ts"], {}) as client:
    print(client.protocol_version, [tool["name"] for tool in client.tools()])
    answer = client.call("cf_list", binding.fill({"kind": "worker", "page": {"limit": 1}}))
    print(answer["status"], [item["label"] for item in answer["data"]["resources"]])
    refused = client.call("cf_inspect", binding.fill({"ref": "not-in-this-project", "view": "summary"}))
    print(refused["status"], refused["error"]["reason"])
```

Run both examples with `PYTHONPATH=clients` in `connectors/cloudflare`. The server gets an empty environment, so it needs the
full path of `node`.

`ControllerBridge` takes a `gefi.model.tool-request.v1` and returns a `gefi.model.tool-result.v1`. It refuses
everything until an owner fills `mapping`. The controller's capabilities `infra_read` and `infra_plan` cover tools that read or
plan. None covers a change. The operator of the controller also grants each plan step its tools and a number of calls, and the
connector's own policy decides each call again. See [the controller](../../../../docs/controller.md).

## Why does a write fail?

Four separate things stop it. Each one alone is enough.

1. The offline server offers no capability that changes something, so `cf_apply`, `cf_deploy` and `cf_rollback` are not listed.
2. A change needs an approval that a person signed for exactly this plan. A model can only write its name.
3. Changes are off by default in the operation register.
4. The connector refuses any transport that is not a mock.

## Troubleshooting

| You see | Cause | Do |
| --- | --- | --- |
| `refusing to start: credential-like variables are set` | The environment was passed on | Start with `env -i` |
| `ERR_MODULE_NOT_FOUND` | `npm ci` was not run, or Session A's files are missing | Install, or use the integrated branch |
| The installed child reports `server_closed` at initialization | The Node version, package files or bundled schema paths may be wrong | Repeat the [installed-file rehearsal](#verify-the-installed-files) and keep the child’s sanitized startup error |
| `ERR_UNKNOWN_FILE_EXTENSION` | Node is older than 22.18 | Update Node |
| A tool is missing in the client | No handler or no capability | See the table in [README.md](README.md) |
| `capability_missing` for a tool that is not listed | You may not use it. The answer is the same for any input, and nothing was sent | Ask the owner of the project |
| `connector_busy` | Too many calls at once. A cancelled call counts until it has really ended | Wait, then repeat |
| `client_busy` | The Python stdio connection already has a request in flight | Wait for that request or use a separate authorized session |
| `protocol_version_unsupported` or `connector_version_unsupported` | The server negotiated an unsupported MCP protocol or advertised another connector version | Check the pinned CLI and server revisions, then start a new session |
| `discovery_malformed`, `cursor_repeated` or `envelope_malformed` | The response failed discovery or result validation | Stop the affected session and keep only the sanitized error code for diagnosis |
| `client_write_timeout`, `client_timeout` or `server_closed` | The peer stopped reading, timed out or disconnected | Follow the [interrupted session runbook](../runbooks/interrupted-client.md) |
| `request_malformed` | A field is missing, extra or wrong | Compare with the card in [tools.md](tools.md) |
| `resource_not_assigned` | Another project's handle, or an invented one. The two look the same on purpose | Use a handle from `cf_list` |
| `cursor_invalid` or `cursor_expired` | The filter changed, or the cursor is old | Start again without a cursor |
| `partial` with gaps | Some data could not be read | Use it and name the gaps |
| `mutation_outcome_unknown` | A change may have happened | **Do not repeat.** Follow [the runbook](../runbooks/restore-safe-version.md) |

## Which clients were really tried

[`clients/compatibility.json`](../../clients/compatibility.json) is the recorded result, written by `clients/real_clients.py`.

| Client | Connected | Same four calls | Note |
| --- | --- | --- | --- |
| Python bridge | passed | passed | |
| Official TypeScript SDK 1.32.3 | passed | passed | It also checks every answer against the output schema |
| Official TypeScript SDK 1.32.3, over HTTP | passed | passed | Against the stand-in server of the tests only, see [http-transport.md](http-transport.md) |
| Codex CLI 0.180.0 | passed | passed | Through its app server. No model chose the calls |
| Claude Code 2.1.358 | passed | passed | A fixed list on the same machine stood in for the model API (`clients/scripted_api.py`). No model chose the calls |
| MLX host | `not_run` | `not_run` | Tested with scripted text and with small invented models only |

`tools/list` shows plain input schemas: one object with no `oneOf`, `anyOf` or `allOf` at the top. The model API behind Claude
Code refuses those, as [reported there](https://github.com/anthropics/claude-code/issues/4886). Claude Code 2.1.358 rewrites
such a schema itself, which was checked here with the scripted API. A host that forwards schemas unchanged does not. The
description names the forms, and the server still checks each call against the exact schema.
