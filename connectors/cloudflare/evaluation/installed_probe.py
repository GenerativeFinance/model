"""Run the same read-only MCP exercise against source and the unpacked connector."""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any

from cf_mcp import PROTOCOL_VERSIONS, Binding, ConnectorError, ControllerBridge, McpClient, canonical_digest
from controller_port import CloudflareInfrastructure

import gefi_model
from gefi_model.contracts import ToolRequest

BINDING = Binding("demo-dev", "dev")
NOW = datetime.fromisoformat("2026-01-01T00:05:00+00:00")
LIST = {"kind": "worker", "page": {"limit": 10}}


def require(condition: object, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def controller_read(client: McpClient) -> dict[str, str]:
    bridge = ControllerBridge(client, BINDING, "mock", frozenset({"cf_list"}), now=lambda: NOW)
    port = CloudflareInfrastructure(bridge)
    body = {
        "request_id": "installed-read",
        "idempotency_key": "a" * 64,
        "task_id": "installed-demo",
        "task_digest": "b" * 64,
        "plan_digest": "c" * 64,
        "step_id": "read",
        "base_sha": "d" * 40,
        "attempt": 1,
        "fencing_token": 1,
        "principal": {"kind": "agent", "id": "offline-reader"},
        "tool": "cf_list",
        "tool_version": "cloudflare.v1",
        "capability": "infra_read",
        "arguments": {"kind": "worker", "page": {"limit": 10}},
        "budget": {
            "wall_seconds": 5,
            "cpu_seconds": 5,
            "memory_mb": 128,
            "disk_mb": 0,
            "max_processes": 1,
            "output_bytes": 100_000,
            "tool_calls": 1,
            "model_tokens": 0,
            "max_attempts": 1,
            "cost_microusd": 0,
        },
        "issued_at": "2026-01-01T00:00:00Z",
        "expires_at": "2026-01-01T01:00:00Z",
    }
    request = ToolRequest.model_validate_json(json.dumps(body))
    result = port.call(request)
    require(result.status == "succeeded" and result.integration == "mock", "installed controller read failed")
    require(
        result.request_id == request.request_id and result.request_digest == canonical_digest(request.to_wire()),
        "controller result identity changed",
    )
    bad = port.call(request.model_copy(update={"tool_version": "cloudflare.v2"}))
    failure = bad.failure.code if bad.failure else None
    require(bad.status == "refused" and failure == "contract_version_unsupported", "unsupported version accepted")
    return {"result": result.status, "incompatible_version": str(failure)}


class WatchedClient(McpClient):
    """The probe can interrupt an issued request without sleeping or guessing a startup delay."""

    def __init__(self, command: list[str], protocol: str) -> None:
        self.sent = Event()
        super().__init__(command, {}, protocol_version=protocol)

    def _write(self, message: dict[str, Any], until: float) -> None:
        super()._write(message, until)
        if message.get("method") == "tools/call":
            self.sent.set()


def interrupt(command: list[str], protocol: str) -> dict[str, str]:
    with McpClient([*command, "--scenario=interrupted_worker_listing"], {}, protocol_version=protocol) as client:
        answer = client.call("cf_list", BINDING.fill(LIST))
        error = answer.get("error")
        require(
            answer["status"] == "error"
            and answer["integration"] == "mock"
            and error
            and error["code"] == "unavailable"
            and error["reason"] == "response_interrupted"
            and "data" not in answer
            and "artifact" not in answer,
            "partial provider response was accepted",
        )
    with (
        WatchedClient([*command, "--scenario=body_stalled"], protocol) as pending,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        future = pool.submit(pending.call, "cf_list", BINDING.fill(LIST))
        require(pending.sent.wait(5), "pending request was not sent")
        pending._process.terminate()
        pending._process.wait(timeout=5)
        try:
            future.result(timeout=5)
        except ConnectorError as terminal:
            if terminal.code != "server_closed":
                raise
        else:
            raise RuntimeError("the interrupted request returned a result")
    return {"provider_body": "response_interrupted", "pending_request": "server_closed"}


def observe(command: list[str], protocol: str, schemas: dict[str, Any]) -> dict[str, Any]:
    start = perf_counter()
    with McpClient(command, {}, protocol_version=protocol) as client:
        require(client.protocol_version == protocol, "supported MCP revision was not negotiated")
        discovery = client.tools()
        names = {tool["name"] for tool in discovery}
        for tool in discovery:
            schemas_of_tool = {name: tool[name] for name in ("inputSchema", "outputSchema")}
            require(schemas_of_tool == schemas.get(tool["name"]), "MCP discovery differs from the packed SDK schemas")
        require(
            {"cf_capabilities", "cf_search", "cf_list", "cf_inspect", "cf_metrics"} <= names,
            "tool discovery incomplete",
        )
        require(names.isdisjoint({"cf_incident", "cf_apply", "cf_deploy", "cf_rollback"}), "disabled tool advertised")
        results = []
        transcript = json.loads(Path(__file__).with_name("transcript-core.json").read_text())
        for step in transcript["steps"]:
            answer = client.call(step["tool"], BINDING.fill(step["arguments"]))
            error = answer.get("error")
            require(
                answer["integration"] == "mock" and answer["status"] == step["expect"]["status"], "unexpected result"
            )
            require((error and error["code"]) == step["expect"]["code"], "unexpected refusal code")
            require(error is None or "data" not in answer, "refusal disclosed data")
            data = answer.get("data")
            # Capability cursors carry session identity. Keep only the offered tool names from discovery above.
            if step["tool"] == "cf_capabilities":
                data = None
            results.append(
                {"tool": step["tool"], "status": answer["status"], "error": error, "data": canonical_digest(data)}
            )
        invalid_form = client.call(
            "cf_inspect", BINDING.fill({"ref": "queue-a", "view": "summary", "page": {"limit": 10}})
        )
        require(
            invalid_form["status"] == "error"
            and invalid_form["error"]["reason"] == "request_malformed"
            and "data" not in invalid_form,
            "the projected input schema weakened runtime validation",
        )
        controller = controller_read(client)
        startup = perf_counter() - start
    interruptions = interrupt(command, protocol)
    started = perf_counter()
    with McpClient(command, {}, protocol_version=protocol) as recovered:
        require(recovered.tools() == discovery, "discovery differed after reconnecting")
        result = recovered.call("cf_list", BINDING.fill(LIST))
        require(result["status"] == "ok", "read did not recover")
        recovery = perf_counter() - started
    return {
        "protocol": client.protocol_version,
        "discovery": canonical_digest(discovery),
        "tool_count": len(discovery),
        "tool_names": sorted(names),
        "transcript": results,
        "invalid_input_variant": "request_malformed",
        "controller": controller,
        "interruption": interruptions,
        "recovery": "fresh_session_read_succeeded",
        "startup_and_reads_ms": round(1000 * startup, 1),
        "recovery_ms": round(1000 * recovery, 1),
    }


def main() -> None:
    require(
        Path(gefi_model.__file__ or "").resolve().is_relative_to(Path(sys.prefix).resolve()), "use the installed wheel"
    )
    node, entry = sys.argv[1:]
    command = [node, "--no-warnings", entry]
    schemas = json.loads(Path(__file__).with_name("sdk-schemas.json").read_text())
    try:
        with McpClient(command, {}, protocol_version="1900-01-01"):
            raise RuntimeError("unsupported protocol accepted")
    except ConnectorError as error:
        if error.code != "protocol_version_unsupported":
            raise
    print(json.dumps({"sessions": [observe(command, version, schemas) for version in PROTOCOL_VERSIONS]}))


if __name__ == "__main__":
    main()
