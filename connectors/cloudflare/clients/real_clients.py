"""Run the common transcript through real client programs against an offline server.

    python3 clients/real_clients.py --node PATH [--core] [--claude PATH] [--codex PATH] [--sdk DIR] [--out FILE]

`--core` uses `mcp/offline.ts`, which is Session A's connector and needs it in the same tree. Without it the server is
the stand-in of the tests.

No model is called and no account is used: each client gets an empty configuration folder. A client that is not given
is recorded as `not_run`. What a client cannot do without a model is recorded as `not_run` too.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from cf_mcp import CF_RESULT_CONTRACT, REFERENCE_RESULT_CONTRACT, Binding, McpClient
from scripted_api import WAIT_TOOL, ScriptedApi, text

ROOT = Path(__file__).resolve().parent.parent
CORE = "--core" in sys.argv[1:]
SERVER = "mcp/offline.ts" if CORE else "tests/F/harness/serve.ts"
TRANSCRIPT = json.loads((ROOT / f"clients/transcript{'-core' if CORE else ''}.json").read_text())
HOST = {
    "requestId": "00000000-0000-4000-8000-000000000001",
    "profile": TRANSCRIPT["profile"],
    "env": "dev",
    "version": 1,
    "deadlineMs": 15000,
}
Json = dict[str, Any]


def outcome(envelope: Json) -> Json:
    """What must be the same everywhere. Audit identifiers and times differ per run."""
    data = json.dumps(envelope.get("data"), sort_keys=True).encode()
    return {
        "status": envelope["status"],
        "code": (envelope.get("error") or {}).get("code"),
        "data_sha256": hashlib.sha256(data).hexdigest(),
    }


def judged(results: list[Json]) -> str:
    wanted = [step["expect"] for step in TRANSCRIPT["steps"]]
    return "passed" if [{k: r[k] for k in ("status", "code")} for r in results] == wanted else "failed"


def clean_env(home: str) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "HOME": home, "TMPDIR": home}


def python_bridge(server: list[str]) -> Json:
    binding = Binding(TRANSCRIPT["profile"], "dev")
    with McpClient(server, {}, result_contract=CF_RESULT_CONTRACT if CORE else REFERENCE_RESULT_CONTRACT) as client:
        results = [outcome(client.call(s["tool"], binding.fill(s["arguments"]))) for s in TRANSCRIPT["steps"]]
        tools = len(client.tools())
        protocol = client.protocol_version
    return {
        "kind": "real_client",
        "version": platform.python_version(),
        "tools": tools,
        "protocol": protocol,
        "transcript": judged(results),
        "results": results,
    }


def claude_code(binary: str, server: list[str]) -> Json:
    with tempfile.TemporaryDirectory() as home:
        env = clean_env(home) | {"CLAUDE_CONFIG_DIR": home}

        def run(*a: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([binary, *a], env=env, cwd=home, capture_output=True, text=True, timeout=90)

        version = run("--version").stdout.split()[0]
        added = run("mcp", "add", "--scope", "local", "cloudflare-sim", "--", *server)
        shown = run("mcp", "get", "cloudflare-sim").stdout
        # The program calls tools only when a model asks. Here a fixed list on this machine asks, and there is no model.
        prefix = "mcp__cloudflare-sim__"
        steps = [(prefix + s["tool"], s["arguments"] | HOST) for s in TRANSCRIPT["steps"]]
        with ScriptedApi(steps, wait_for="cloudflare-sim") as api:
            env |= {
                "ANTHROPIC_BASE_URL": api.url,
                "ANTHROPIC_API_KEY": "scripted-no-account",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1",
                "ENABLE_TOOL_SEARCH": "false",
            }
            asked = run("-p", "Run the transcript.", "--allowedTools", WAIT_TOOL, *sorted({name for name, _ in steps}))
        results = [outcome(json.loads(text(result))) for result in api.results]
    return {
        "kind": "real_client",
        "version": version,
        "connect": "passed" if added.returncode == 0 and "Connected" in shown else "failed",
        "tools": len(api.tools),
        "waited_for_discovery": api.waited,
        "transcript": judged(results) if asked.returncode == 0 and not api.refusals else "failed",
        "results": results,
        "note": "A fixed list on this machine stood in for the model API. No model chose these calls.",
    }


def codex(binary: str, server: list[str]) -> Json:
    # Codex refuses to create helpers when its home is under the system's temporary folder, so use the user's cache.
    base = Path.home() / ".cache"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as home:
        config = (
            f"[mcp_servers.cloudflare-sim]\ncommand = {json.dumps(server[0])}\nargs = {json.dumps(server[1:])}\n"
            "startup_timeout_sec = 20\n"
        )
        Path(home, "config.toml").write_text(config)
        env = clean_env(home) | {"CODEX_HOME": home}
        version = subprocess.run(
            [binary, "--version"], env=env, capture_output=True, text=True, timeout=60
        ).stdout.split()[-1]
        process = subprocess.Popen(
            [binary, "app-server"],
            env=env,
            cwd=home,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        stdin, stdout = process.stdin, process.stdout
        if stdin is None or stdout is None:
            raise RuntimeError("no pipes")
        count = 0

        def ask(method: str, params: Json) -> Json:
            nonlocal count
            count += 1
            stdin.write(json.dumps({"id": count, "method": method, "params": params}) + "\n")
            stdin.flush()
            for line in stdout:
                message = json.loads(line)
                if message.get("id") == count and "method" not in message:
                    if "error" in message:
                        raise RuntimeError(f"{method}: {message['error'].get('message')}")
                    return dict(message["result"])
            raise RuntimeError("codex closed")

        try:
            ask(
                "initialize",
                {"clientInfo": {"name": "transcript", "version": "1"}, "capabilities": {"experimentalApi": True}},
            )
            stdin.write('{"method":"initialized"}\n')
            listed = ask("mcpServerStatus/list", {})["data"]
            tools = next(len(s["tools"]) for s in listed if s["name"] == "cloudflare-sim")
            thread = ask("thread/start", {"cwd": home, "ephemeral": True})["thread"]["id"]
            results = []
            for step in TRANSCRIPT["steps"]:
                answer = ask(
                    "mcpServer/tool/call",
                    {
                        "server": "cloudflare-sim",
                        "threadId": thread,
                        "tool": step["tool"],
                        "arguments": step["arguments"] | HOST,
                    },
                )
                results.append(outcome(answer["structuredContent"]))
        finally:
            stdin.close()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    return {
        "kind": "real_client",
        "version": version,
        "tools": tools,
        "transcript": judged(results),
        "results": results,
        "note": "Called through the app server. No model chose these calls.",
    }


SDK = """
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
const [dir, server, steps, host] = process.argv.slice(2);
const load = createRequire(dir + '/');
const { Client } = load('@modelcontextprotocol/sdk/client/index.js');
const { StdioClientTransport } = load('@modelcontextprotocol/sdk/client/stdio.js');
const [command, ...args] = JSON.parse(server);
const client = new Client({ name: 'sdk-check', version: '1' });
let transport = new StdioClientTransport({ command, args, env: {} });
if (command.startsWith('http://127.0.0.1:')) {
  const { StreamableHTTPClientTransport } = load('@modelcontextprotocol/sdk/client/streamableHttp.js');
  const requestInit = { headers: { authorization: args[0] } };
  transport = new StreamableHTTPClientTransport(new URL(command), { requestInit });
}
await client.connect(transport);
const { tools } = await client.listTools();
const envelopes = [];
for (const { tool, arguments: own } of JSON.parse(steps)) {
  const answer = await client.callTool({ name: tool, arguments: { ...own, ...JSON.parse(host) } });
  envelopes.push(answer.structuredContent);
}
if (transport.terminateSession) await transport.terminateSession();
await client.close();
const version = JSON.parse(readFileSync(dir + '/node_modules/@modelcontextprotocol/sdk/package.json')).version;
console.log(JSON.stringify({ version, tools: tools.length, envelopes }));
"""


def sdk(directory: str, node: str, server: list[str]) -> Json:
    with tempfile.TemporaryDirectory() as home:
        script = Path(home, "check.mjs")
        script.write_text(SDK)
        done = subprocess.run(
            [node, str(script), directory, json.dumps(server), json.dumps(TRANSCRIPT["steps"]), json.dumps(HOST)],
            env=clean_env(home),
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    found = json.loads(done.stdout)
    results = [outcome(e) for e in found["envelopes"]]
    return {
        "kind": "real_client",
        "version": found["version"],
        "tools": found["tools"],
        "transcript": judged(results),
        "results": results,
        "note": "The SDK also checks every result against the tool's output schema.",
    }


def sdk_http(directory: str, node: str) -> Json:
    """The same client over HTTP on 127.0.0.1. The server is the stand-in of the tests and ends with this function."""
    command = [node, "--no-warnings", str(ROOT / "tests/F/harness/serve-http.ts")]
    with subprocess.Popen(command, env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
        try:
            address = json.loads(server.stdout.readline() if server.stdout else "")
            found = sdk(directory, node, [address["url"], f"Bearer {address['token']}"])
        finally:
            if server.stdin:
                server.stdin.close()
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                server.kill()
    return found | {"note": "Streamable HTTP for local tests. Nothing outside the tests opens this port."}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node", required=True)
    parser.add_argument("--core", action="store_true")
    parser.add_argument("--revision", help="full commit SHA of a clean connector checkout")
    for name in ("claude", "codex", "sdk", "out"):
        parser.add_argument(f"--{name}")
    options = parser.parse_args()
    source = None
    if options.revision:

        def git(*args: str) -> str:
            return subprocess.check_output(["git", *args], cwd=ROOT, text=True, timeout=10).strip()

        if (
            not re.fullmatch(r"[0-9a-f]{40}", options.revision)
            or options.revision != git("rev-parse", "HEAD")
            or git("status", "--porcelain")
        ):
            parser.error("--revision must match the clean checkout")
        source = {"revision": options.revision, "tree": git("rev-parse", "HEAD^{tree}")}
    server = ["env", "-i", "PATH=/usr/bin:/bin", str(Path(options.node).resolve()), "--no-warnings", str(ROOT / SERVER)]
    absent = {"kind": "real_client", "transcript": "not_run", "reason": "The program was not given."}
    clients: Json = {
        "python_bridge": python_bridge(server),
        "claude_code": claude_code(options.claude, server) if options.claude else absent,
        "codex_cli": codex(options.codex, server) if options.codex else absent,
        "official_typescript_sdk": sdk(options.sdk, options.node, server) if options.sdk else absent,
        "official_typescript_sdk_http": sdk_http(options.sdk, options.node)
        if options.sdk and not CORE
        else absent | {"reason": "Only the stand-in server is offered over HTTP." if CORE else absent["reason"]},
        "mlx_host": {
            "kind": "simulation",
            "transcript": "not_run",
            "reason": "No MLX runtime or model here. tests/F/clients_test.py runs the host with scripted model output.",
        },
    }
    compared = sorted(
        name for name, result in clients.items() if result.get("transcript") == "passed" and "results" in result
    )
    same = {json.dumps(clients[name]["results"], sort_keys=True) for name in compared}
    report = {
        "contract": "cf.client.compatibility.v1",
        "integration": "mock",
        "source": source,
        "server": f"{SERVER} (simulated provider)",
        "platform": f"{platform.system()} {platform.machine()}",
        "compared_clients": compared,
        "identical_results": len(same) == 1 if len(compared) >= 2 else None,
        "qualifies": False,
        "clients": clients,
    }
    printed = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if options.out:
        Path(options.out).write_text(printed)
    print(printed, end="")
    bad = any("failed" in (c.get("transcript"), c.get("connect")) for c in clients.values())
    return 1 if bad or report["identical_results"] is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
