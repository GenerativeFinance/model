"""Client adapters against the offline demo server. integration: mock

The controller contracts live in the model repository's Python package. Set GEFI_MODEL_SRC to its `src` folder, and run
with an interpreter that has pydantic, to check the bridge against them. Without it that test is skipped, not passed.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "clients"))
from cf_mcp import (  # noqa: E402
    CAPABILITIES,
    CF_RESULT_CONTRACT,
    REFERENCE_RESULT_CONTRACT,
    STATUS,
    Binding,
    ConnectorError,
    ControllerBridge,
    LocalModelHost,
    McpClient,
    model_tools,
    parse_call,
)
from scripted_api import ScriptedApi  # noqa: E402

NODE = shutil.which("node")
SERVER = [NODE or "node", "--no-warnings", str(ROOT / "tests/F/harness/serve.ts")]
BINDING = Binding("demo-gefi", "dev", 5000)
STEPS = json.loads((ROOT / "clients/transcript.json").read_text())["steps"]
HANDSHAKE = """
import json, sys
hello = json.loads(sys.stdin.readline())
print(json.dumps({"jsonrpc": "2.0", "id": hello["id"], "result": {
    "protocolVersion": hello["params"]["protocolVersion"],
    "serverInfo": {"name": "cloudflare-connector", "version": "1"},
}}), flush=True)
sys.stdin.readline()
"""


def request(tool: str = "cf_list", arguments: dict | None = None, **changes: object) -> dict:
    return {
        "contract": "gefi.model.tool-request.v1",
        "request_id": "request-1",
        "idempotency_key": "a" * 64,
        "task_id": "task-1",
        "task_digest": "b" * 64,
        "plan_digest": "c" * 64,
        "step_id": "step-1",
        "base_sha": "d" * 40,
        "attempt": 1,
        "fencing_token": 2,
        "principal": {"kind": "agent", "id": "engineer"},
        "tool": tool,
        "tool_version": "cloudflare.v1",
        "capability": "infra_read",
        "arguments": {"kind": "worker", "page": {"limit": 10}} if arguments is None else arguments,
        "read_paths": [],
        "write_paths": [],
        "budget": {
            "wall_seconds": 5,
            "cpu_seconds": 5,
            "memory_mb": 128,
            "disk_mb": 0,
            "max_processes": 1,
            "output_bytes": 100_000,
            "tool_calls": 3,
            "model_tokens": 0,
            "max_attempts": 1,
            "cost_microusd": 0,
        },
        "issued_at": "2026-01-01T00:00:00Z",
        "expires_at": "2026-01-01T01:00:00Z",
        **changes,
    }


class ClientsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = McpClient(SERVER, {}, result_contract=REFERENCE_RESULT_CONTRACT)
        self.addCleanup(self.client.close)

    def bridge(self, *tools: str) -> ControllerBridge:
        return ControllerBridge(
            self.client, BINDING, "mock", frozenset(tools), now=lambda: datetime(2026, 1, 1, 0, 30, tzinfo=UTC)
        )

    def test_same_transcript_through_model_host_and_controller(self) -> None:
        direct = [self.client.call(s["tool"], BINDING.fill(s["arguments"])) for s in STEPS]
        by_model = []
        for step in STEPS:
            host = LocalModelHost(
                self.client, BINDING, lambda _, s=step: json.dumps({"name": s["tool"], "arguments": s["arguments"]})
            )
            by_model.append(host.run("scripted"))
        bridge = self.bridge(*(s["tool"] for s in STEPS))
        by_controller = [
            bridge.run(request(s["tool"], s["arguments"], request_id=f"r{i}", task_id=f"t{i}"))
            for i, s in enumerate(STEPS)
        ]
        for step, a, b, c in zip(STEPS, direct, by_model, by_controller, strict=True):
            self.assertEqual(a["status"], step["expect"]["status"])
            self.assertEqual((a.get("data"), a.get("error")), (b.get("data"), b.get("error")))
            self.assertEqual((a.get("data"), a.get("error")), (c["output"].get("data"), c["output"].get("error")))
        self.assertEqual([c["status"] for c in by_controller], ["succeeded", "succeeded", "refused", "succeeded"])

    def test_the_bridge_refuses_what_the_controller_contract_cannot_express(self) -> None:
        self.assertEqual(self.bridge().run(request())["failure"]["code"], "capability_unsupported")
        bridge = self.bridge("cf_list")
        cases = {
            "contract_version_unsupported": {"tool_version": "cloudflare.v2"},
            "capability_unsupported": {"capability": "patch_propose"},
            "request_expired": {"expires_at": "2026-01-01T00:30:00Z"},
            "paths_unsupported": {"read_paths": ["src/a.py"]},
            "host_field_supplied": {"arguments": {"kind": "worker", "profile": "other"}, "task_id": "task-2"},
        }
        for code, change in cases.items():
            result = bridge.run(request(**change))
            self.assertEqual((result["status"], result["failure"]["code"]), ("refused", code))
        self.assertEqual(bridge.run(request(fencing_token=5))["status"], "succeeded")
        self.assertEqual(bridge.run(request(fencing_token=4))["failure"]["code"], "lease_superseded")

    def test_no_host_can_bridge_a_change_and_every_tool_is_decided(self) -> None:
        for tools in ({"cf_apply"}, {"cf_list", "cf_deploy"}, {"cf_rollback"}, {"cf_shell"}):
            with self.assertRaises(ConnectorError) as caught:
                self.bridge(*tools)
            self.assertEqual(caught.exception.code, "tool_not_bridged")
        cards = json.loads((ROOT / "contracts/v1/generated/manifest.json").read_text())["tools"]
        changing = {card["name"] for card in cards if card["mutates"]}
        self.assertEqual(changing, {"cf_apply", "cf_deploy", "cf_rollback"})
        self.assertEqual(set(CAPABILITIES), {card["name"] for card in cards} - changing)
        bridge = self.bridge("cf_job", "cf_incident")
        for tool, capability, arguments in (
            ("cf_job", "infra_read", {"jobRef": "job_000000000000", "action": "stop"}),
            ("cf_incident", "infra_plan", {"mode": "submit"}),
        ):
            result = bridge.run(request(tool, arguments, capability=capability, task_id=tool))
            self.assertEqual(result["failure"]["code"], "action_not_bridged")

    def test_the_scripted_model_api_calls_in_order_and_refuses_what_the_real_one_refuses(self) -> None:
        def tool(name: str, **schema: object) -> dict[str, object]:
            return {"name": name, "input_schema": {"type": "object", **schema}}

        with ScriptedApi([("mcp__x__a", {"n": 1})]) as api:
            self.assertTrue(api.url.startswith("http://127.0.0.1:"))
            self.assertEqual(api.next({"tools": [tool("Bash")], "messages": []}), (200, None))
            sent = {"tools": [tool("mcp__x__a")], "messages": [{"role": "user", "content": "go"}]}
            self.assertEqual(api.next(sent), (200, {"id": "toolu_0", "name": "mcp__x__a", "input": {"n": 1}}))
            back = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_0", "content": "{}"}]}
            self.assertEqual(api.next(sent | {"messages": [*sent["messages"], back]}), (200, None))
            self.assertEqual(len(api.results), 1)
            status, why = api.next(sent | {"tools": [tool("mcp__x__a", oneOf=[])]})
            self.assertEqual((status, len(api.refusals)), (400, 1))
            self.assertIn("does not support oneOf", why)

    def test_the_scripted_client_waits_once_for_its_mcp_server(self) -> None:
        delayed = {"tools": [{"name": "WaitForMcpServers"}], "messages": []}
        with ScriptedApi([("mcp__demo__read", {})], wait_for="demo") as api:
            self.assertEqual(
                api.next(delayed),
                (200, {"id": "toolu_mcp_ready", "name": "WaitForMcpServers", "input": {"servers": ["demo"]}}),
            )
            ready = {"type": "tool_result", "tool_use_id": "toolu_mcp_ready", "content": "ready"}
            announced = {"tools": [{"name": "mcp__demo__read", "input_schema": {"type": "object"}}]}
            self.assertEqual(
                api.next(announced | {"messages": [{"content": [ready]}]}),
                (200, {"id": "toolu_0", "name": "mcp__demo__read", "input": {}}),
            )
            self.assertEqual(api.results, [])
            self.assertEqual(api.next(delayed), (400, "MCP tools unavailable after readiness wait"))

    def test_budgets(self) -> None:
        bridge = self.bridge("cf_list")
        small = request()
        small["budget"] |= {"tool_calls": 1, "output_bytes": 50}
        first = bridge.run(small)
        self.assertEqual((first["truncated"], list(first["output"])), (True, ["auditId"]))
        self.assertEqual(bridge.run(small)["failure"]["code"], "budget_exhausted")

    def test_every_connector_code_has_a_mapping_and_unknown_effects_are_final(self) -> None:
        codes = {
            "invalid",
            "denied",
            "unavailable",
            "rate_limited",
            "stale",
            "conflict",
            "partial",
            "timeout",
            "unknown_effect",
            "internal",
        }
        self.assertEqual(set(STATUS), codes)
        self.assertEqual(STATUS["unknown_effect"], ("failed", False))

    @unittest.skipUnless(os.environ.get("GEFI_MODEL_SRC"), "GEFI_MODEL_SRC is not set")
    def test_against_the_real_controller_contracts(self) -> None:
        sys.path.insert(0, os.environ["GEFI_MODEL_SRC"])
        from gefi_model.contracts.tools import ToolRequest, ToolResult

        bridge = self.bridge("cf_list", "cf_inspect", "cf_metrics")
        window = {"from": "2025-12-31T00:00:00Z", "to": "2026-01-01T00:00:00Z"}
        ref = self.client.call("cf_list", BINDING.fill({"kind": "worker", "page": {"limit": 1}}))["data"]["resources"][
            0
        ]["ref"]
        metrics = {"refs": [ref], "metric": "requests", "window": window, "bucketSeconds": 3600, "page": {"limit": 1}}
        for body in (
            request(),
            request("cf_inspect", {"ref": "ref_unknown00", "view": "summary"}, task_id="t2"),
            request("cf_apply", {}),
            request("cf_metrics", metrics, task_id="t3"),
        ):
            parsed = ToolRequest.model_validate_json(json.dumps(body))
            result = ToolResult.model_validate_json(json.dumps(bridge.run(body)))
            self.assertEqual(result.request_digest, parsed.digest())
            self.assertEqual(result.integration.value, "mock")

    def test_model_output_is_parsed_strictly(self) -> None:
        names = frozenset({"cf_list"})
        for text in (
            'Sure! {"name":"cf_list","arguments":{}}',
            '{"name":"cf_list","name":"cf_list","arguments":{}}',
            '{"name":"cf_list"}',
            '{"name":"cf_list","arguments":[]}',
            '{"name":[],"arguments":{}}',
            '{"name":"cf_list","arguments":{"x":NaN}}',
            "[" * 100_000,
        ):
            with self.assertRaises(ConnectorError) as caught:
                parse_call(text, names)
            self.assertEqual(caught.exception.code, "call_malformed")
        with self.assertRaises(ConnectorError) as caught:
            parse_call('{"name":"cf_shell","arguments":{}}', names)
        self.assertEqual(caught.exception.code, "tool_unknown")

    def test_repair_is_bounded_and_never_used_for_changes(self) -> None:
        good = json.dumps({"name": "cf_list", "arguments": {"kind": "worker", "page": {"limit": 5}}})
        bad = json.dumps({"name": "cf_list", "arguments": {"kind": "servers", "page": {"limit": 5}}})
        answers = iter([bad, "not json", good])
        host = LocalModelHost(self.client, BINDING, lambda _: next(answers))
        self.assertEqual(host.run("list workers")["status"], "ok")
        self.assertEqual([t["code"] for t in host.transcript], ["invalid", "call_malformed", None])
        for text, code in (
            (bad, "repairs_exhausted"),
            (json.dumps({"name": "cf_apply", "arguments": {}}), "change_not_repaired"),
        ):
            asked: list[int] = []
            with self.assertRaises(ConnectorError) as caught:
                LocalModelHost(self.client, BINDING, lambda _, t=text, a=asked: a.append(1) or t).run("x")
            self.assertEqual(caught.exception.code, code)
            self.assertLessEqual(len(asked), 3)

    def test_a_partial_answer_is_an_answer(self) -> None:
        base = {"contract": REFERENCE_RESULT_CONTRACT, "tool": "cf_deploy"}
        partial = {
            **base,
            "status": "partial",
            "data": {},
            "coverage": {"complete": False, "gaps": ["health_not_checked"]},
        }
        for envelope, accepted in (
            (partial, True),
            ({**partial, "coverage": {"complete": True, "gaps": []}}, False),
            ({**base, "status": "error", "data": {}, "error": {"code": "denied", "retryable": False}}, False),
            ({**base, "status": "ok"}, False),
            ({**partial, "tool": "cf_list"}, False),
            ({"status": "done"}, False),
            (None, False),
        ):
            with mock.patch.object(self.client, "request", return_value={"structuredContent": envelope}):
                if accepted:
                    self.assertEqual(self.client.call("cf_deploy", {}), partial)
                    continue
                with self.assertRaises(ConnectorError) as caught:
                    self.client.call("cf_deploy", {})
                self.assertEqual(caught.exception.code, "envelope_malformed")

    def test_invalid_error_text_is_refused_by_the_controller(self) -> None:
        envelope = {
            "contract": REFERENCE_RESULT_CONTRACT,
            "tool": "cf_list",
            "status": "error",
            "error": {"code": "denied", "retryable": False},
        }
        for error in (envelope["error"], {**envelope["error"], "message": {"untrusted": "text"}}):
            with mock.patch.object(
                self.client, "request", return_value={"structuredContent": {**envelope, "error": error}}
            ):
                answer = self.bridge("cf_list").run(request())
            self.assertEqual(answer["status"], "refused")
            self.assertEqual(answer["failure"]["code"], "envelope_malformed")
            self.assertFalse(answer["failure"]["retryable"])
            self.assertEqual(answer["output"], {})

    def test_core_accepts_only_an_opaque_artifact_in_place_of_inline_data(self) -> None:
        with McpClient(SERVER, {}, result_contract=CF_RESULT_CONTRACT) as core:
            result = {
                "contract": CF_RESULT_CONTRACT,
                "tool": "cf_list",
                "status": "ok",
                "artifact": "scoped-artifact-7",
                "data": None,
            }
            with mock.patch.object(core, "request", return_value={"structuredContent": result}):
                self.assertEqual(core.call("cf_list", {}), result)
            for changed in (
                {**result, "artifact": "https://example.test/data"},
                {**result, "artifact": "deadbeef" * 4},
                {**result, "data": {"too": "many representations"}},
                {key: value for key, value in result.items() if key != "data"},
                {**result, "artifact": None},
            ):
                with (
                    mock.patch.object(core, "request", return_value={"structuredContent": changed}),
                    self.assertRaises(ConnectorError) as caught,
                ):
                    core.call("cf_list", {})
                self.assertEqual(caught.exception.code, "envelope_malformed")

    def test_a_failure_never_carries_an_artifact(self) -> None:
        envelope = {
            "contract": REFERENCE_RESULT_CONTRACT,
            "tool": "cf_list",
            "status": "error",
            "error": {"code": "denied", "message": "The request was refused.", "retryable": False},
            "artifact": "opaque-handle",
        }
        with mock.patch.object(self.client, "request", return_value={"structuredContent": envelope}):
            result = self.bridge("cf_list").run(request())
        self.assertEqual(
            (result["status"], result["failure"]["code"], result["output"]), ("refused", "envelope_malformed", {})
        )

    def test_model_tools_hide_host_fields(self) -> None:
        for tool in model_tools(self.client.tools()):
            self.assertFalse({"profile", "env", "requestId"} & set(tool["function"]["parameters"]["properties"]))

    def test_model_tools_handle_alternative_forms(self) -> None:
        form = lambda name: {"type": "object", "properties": {"profile": {}, name: {}}, "required": ["profile", name]}  # noqa: E731
        [tool] = model_tools(
            [{"name": "t", "description": "", "inputSchema": {"type": "object", "oneOf": [form("a"), form("b")]}}]
        )
        forms = tool["function"]["parameters"]["oneOf"]
        self.assertEqual([(list(f["properties"]), f["required"]) for f in forms], [(["a"], ["a"]), (["b"], ["b"])])

    def test_restricted_profile_sees_fewer_tools(self) -> None:
        with McpClient([*SERVER, "--profile=restricted"], {}) as client:
            self.assertEqual({t["name"] for t in client.tools()}, {"cf_capabilities", "cf_list", "cf_job"})

    def test_discovery_checks_schema_shapes_and_cursor_progress(self) -> None:
        tool = self.client.tools()[0]
        for pages, code in (
            ([{"tools": [None]}], "discovery_malformed"),
            ([{"tools": [{**tool, "inputSchema": []}]}], "discovery_malformed"),
            ([{"tools": [{**tool, "inputSchema": {"type": "object"}}]}], "discovery_malformed"),
            ([{"tools": [{**tool, "annotations": {"readOnlyHint": "false"}}]}], "discovery_malformed"),
            ([{"tools": [tool, tool]}], "discovery_malformed"),
            ([{"tools": [], "nextCursor": 7}], "discovery_malformed"),
            ([{"tools": [], "nextCursor": "again"}] * 2, "cursor_repeated"),
        ):
            with mock.patch.object(self.client, "request", side_effect=pages):
                with self.assertRaises(ConnectorError) as caught:
                    self.client.tools()
                self.assertEqual(caught.exception.code, code)

    def test_the_server_refuses_to_start_beside_credentials(self) -> None:
        with self.assertRaises(ConnectorError) as caught:
            McpClient(SERVER, {"CLOUDFLARE_API_TOKEN": "synthetic"})
        self.assertEqual(caught.exception.code, "server_closed")

    def test_a_server_that_answers_badly_gives_a_code_and_never_a_crash(self) -> None:
        """Each answer is what a broken server could say to the first request."""
        answers = {
            "server_output_malformed": [
                "[]",
                "1",
                "null",
                "{nope",
                '{"jsonrpc":"2.0","id":1}',
                '{"jsonrpc":"2.0","id":1,"result":[]}',
                '{"jsonrpc":"2.0","id":true,"result":{}}',
                '{"jsonrpc":"2.0","id":1,"id":2,"result":{}}',
                '{"jsonrpc":"1.0","id":1,"result":{}}',
                '{"jsonrpc":"2.0","id":1,"result":{},"error":{"code":-1,"message":"discarded"}}',
                "[" * 5000,
            ],
            "protocol_version_unsupported": ['{"jsonrpc":"2.0","id":1,"result":{}}'],
            "connector_version_unsupported": [
                '{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-11-25","serverInfo":{"name":"cloudflare-connector","version":"2"}}}'
            ],
            "protocol_error": ['{"jsonrpc":"2.0","id":1,"error":{"code":-32001,"message":"discarded"}}'],
            "server_closed": [""],
        }
        script = (
            "import sys; sys.stdin.readline(); line = sys.argv[1]\nif line: print(line, flush=True); sys.stdin.read()"
        )
        for code, lines in answers.items():
            for line in lines:
                with self.subTest(line=line[:30]), self.assertRaises(ConnectorError) as caught:
                    McpClient([sys.executable, "-c", script, line], {}, timeout=5)
                self.assertEqual(caught.exception.code, code)

    def test_supported_older_protocol_and_new_session(self) -> None:
        with McpClient(SERVER, {}, protocol_version="2025-06-18", result_contract=REFERENCE_RESULT_CONTRACT) as client:
            self.assertEqual(client.protocol_version, "2025-06-18")
            self.assertTrue(client.tools())

    def test_overlapping_calls_cancel_and_late_reply(self) -> None:
        script = (
            HANDSHAKE
            + """
old = json.loads(sys.stdin.readline())
cancel = json.loads(sys.stdin.readline())
assert cancel["method"] == "notifications/cancelled" and cancel["params"]["requestId"] == old["id"]
new = json.loads(sys.stdin.readline())
for request in (old, new):
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"method":request["method"]}}), flush=True)
"""
        )
        with McpClient([sys.executable, "-c", script], {}, timeout=2) as client:
            waiting = threading.Event()
            write = client._write
            errors: list[str] = []

            def observed(message: dict, until: float) -> None:
                write(message, until)
                if message["method"] == "first":
                    waiting.set()

            def first() -> None:
                try:
                    client.request("first", {})
                except ConnectorError as error:
                    errors.append(error.code)

            with mock.patch.object(client, "_write", side_effect=observed):
                worker = threading.Thread(target=first)
                worker.start()
                self.assertTrue(waiting.wait(1))
                with self.assertRaises(ConnectorError) as caught:
                    client.request("competing", {})
                self.assertEqual(caught.exception.code, "client_busy")
                client.cancel()
                worker.join(1)
                self.assertEqual(errors, ["cancelled"])
                self.assertEqual(client.request("after", {}), {"method": "after"})

    def test_busy_peer_cannot_extend_the_answer_deadline(self) -> None:
        script = (
            HANDSHAKE
            + """
sys.stdin.readline()
for _ in range(500000):
    print('{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}', flush=True)
"""
        )
        with McpClient([sys.executable, "-c", script], {}, timeout=0.3) as client:
            with self.assertRaises(ConnectorError) as caught:
                client.request("ping", {})
            self.assertEqual(caught.exception.code, "client_timeout")
            # The reader is deliberately backpressured. Stop the synthetic peer without waiting for it to drain.
            client._process.terminate()

    @unittest.skipUnless(os.name == "posix", "requires POSIX pipe polling")
    def test_peer_that_stops_reading_cannot_extend_the_write_deadline(self) -> None:
        with McpClient([sys.executable, "-c", HANDSHAKE + "\nimport time; time.sleep(20)"], {}, timeout=0.3) as client:
            with self.assertRaises(ConnectorError) as caught:
                client.request("ping", {"large": "x" * 250_000})
            self.assertEqual(caught.exception.code, "client_write_timeout")
            client._process.terminate()

    def test_a_silent_server_times_out(self) -> None:
        with self.assertRaises(ConnectorError) as caught:
            McpClient([sys.executable, "-c", "import sys; sys.stdin.read()"], {}, timeout=0.3)
        self.assertEqual(caught.exception.code, "client_timeout")


if __name__ == "__main__":
    unittest.main()
