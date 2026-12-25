"""Records real answers of GeFi's protocol components to synthetic input, on loopback only.

    python cases/federation/capture.py --platform PIN/platform --binaries TARGET/debug --out cases/federation/captured

PIN is an unmodified copy of GeFi at the pinned commit, and TARGET holds the two services built from it. Needs numpy,
jsonschema and dp-accounting 0.6.0. All tokens and keys are made for the run and are not recorded.
"""

import argparse
import base64
import copy
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PIN = "a81d26931d59006789e1157a0260df00c39da205"
A = "a" * 64
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DRIVER = """
import dataclasses, json, sys
sys.path.insert(0, sys.argv[1])
args = json.loads(sys.argv[3])
if sys.argv[2] == "round":
    import coordinator
    print(json.dumps(coordinator.run_round(**args)))
elif sys.argv[2] == "release":
    import gefi_privacy_accountant as g
    g.require_production_release()
else:
    import gefi_privacy_accountant as g
    items = [g.Exposure(**{**e, "policy": g.GaussianPolicy(**e["policy"])}) for e in args.pop("exposures")]
    print(json.dumps(dataclasses.asdict(g.account(exposures=items, **args))))
"""


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def service(binary, env, port):
    process = subprocess.Popen([str(binary)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    try:
        for _ in range(600):
            try:
                OPENER.open(f"http://127.0.0.1:{port}/health", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        yield
    finally:
        process.kill()
        process.wait()


def http(port, path, body=None, token=None):
    headers = {"content-type": "application/json"} | ({"authorization": f"Bearer {token}"} if token else {})
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", None if body is None else body.encode(), headers)
    try:
        with OPENER.open(request, timeout=40) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


class Recorder:
    def __init__(self, out):
        self.out = out

    def save(self, name, operation, mode, request, status, response, log="", trusted=None):
        text = request if isinstance(request, str) else json.dumps(request)
        exchange = {
            "contract": "gefi.model.protocol-exchange.v1", "exchange_id": name, "origin": "captured",
            "source_revision": PIN, "operation": operation, "mode": mode,
            "trusted": {"round_id": None, "participants": [], "model_version_hash": None, "cohort_policy": None,
                        "admission": None} | (trusted or {}),
            "request": text, "status": status, "response": response, "log": log, "claims": [],
        }  # fmt: skip
        (self.out / f"{name}.json").write_text(json.dumps(exchange, indent=2) + "\n")
        print(name, status, response[:90].replace("\n", " ") or log[-90:])


def run(command):
    done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)  # noqa: S603
    return done.returncode, done.stdout, done.stderr.strip().rpartition("\n")[2]


def commands(record, services, scratch):
    def client(name, args, mode="simulation"):
        flags = {"participant_id": "--participant-id", "model_version_hash": "--model-version-hash", "seed": "--seed"}
        line = [sys.executable, str(services / "fl-client/client.py")]
        for key, value in args.items():
            line += ["--simulation"] * value if key == "simulation" else [flags[key], str(value)]
        record.save(name, "fl-client.run", mode, args, *run(line))

    client("fl-client-simulation", {"participant_id": "synthetic-a", "simulation": True})
    client("fl-client-production", {"participant_id": "synthetic-a", "simulation": False}, "production")
    client("fl-client-bad-participant", {"participant_id": "../other", "simulation": True})

    def driver(name, folder, kind, operation, args, mode):
        line = [sys.executable, "-c", DRIVER, str(services / folder), kind, json.dumps(args)]
        record.save(name, operation, mode, args, *run(line))

    for name, args, mode in (
        ("fl-round-simulation", {"num_clients": 3, "min_cohort": 3, "simulation": True}, "simulation"),
        ("fl-round-production", {"num_clients": 3, "min_cohort": 3, "simulation": False}, "production"),
        ("fl-round-cohort", {"num_clients": 2, "min_cohort": 3, "simulation": True}, "simulation"),
    ):
        driver(name, "fl-coordinator", "round", "fl-coordinator.run-round", args, mode)

    policy = {"clip_norm": 1.0, "noise_multiplier": 2.0, "dimensions": 2, "roster_size": 3}
    first = {"exposure_id": "release-1", "protected_scope_id": "scope-a", "model_id": "model-a", "artifact_digest": A,
             "policy": policy}  # fmt: skip
    second = {**first, "exposure_id": "release-2", "policy": {**policy, "noise_multiplier": 3.0}}
    for name, exposures in (
        ("accountant-history", [first, second, first]),
        ("accountant-mixed-scope", [first, {**second, "protected_scope_id": "scope-b"}]),
        ("accountant-reused-identity", [first, {**first, "artifact_digest": "b" * 64}]),
        ("accountant-adjacency", [{**first, "policy": {**policy, "adjacency": "replace_one"}}]),
        ("accountant-sampling", [{**first, "policy": {**policy, "sampling_rate": 0.1}}]),
    ):
        args = {"protected_scope_id": "scope-a", "exposures": exposures, "delta": 1e-5}
        driver(name, "privacy-accountant", "account", "privacy-accountant.account", args, "unstated")
    driver("accountant-release", "privacy-accountant", "release", "privacy-accountant.require-production-release", {},
           "production")  # fmt: skip

    def prover(name, args, mode):
        flags = {"model_hash": "--model-hash", "round_id": "--round-id", "cohort_size": "--cohort-size",
                 "aggregate_commitment": "--aggregate-commitment"}  # fmt: skip
        line = [sys.executable, str(services / "zk-prover/prove.py"), "aggregate", "--out", str(scratch / name)]
        for key, value in args.items():
            line += ["--simulation"] * value if key == "simulation" else [flags[key], str(value)]
        record.save(name, "zk-prover.manifest", mode, args, *run(line))

    asked = {"model_hash": A, "round_id": "round-1", "aggregate_commitment": A, "cohort_size": 3, "simulation": True}
    prover("prover-stub", asked, "simulation")
    prover("prover-stub-dotted-round", asked | {"round_id": "round.1"}, "simulation")
    prover("prover-production", asked | {"simulation": False}, "production")
    for name, extra in (("prover-fixture-no-backend", {}), ("prover-fixture-shape", {"clients": 5})):
        line = [sys.executable, str(services / "zk-prover/prove.py"), "fzknum-fixture", "--out", str(scratch / name)]
        code, out, log = run(line + [f"--{key}={value}" for key, value in extra.items()])
        log = log.split("Command")[0] + "Command failed" if "Command" in log else log  # Drops local paths.
        record.save(name, "zk-prover.fzknum-fixture", "unstated", extra, code, out, log)


def unconfigured(record, binaries, fixtures):
    base = {key: value for key, value in os.environ.items() if not key.startswith("GEFI_")}
    port = free_port()
    with service(binaries / "gefi-secagg", {**base, "SECAGG_BIND": f"127.0.0.1:{port}"}, port):

        def aggregate(name, **changes):
            body = {"round_id": "round-1", "model_version_hash": A, "masked_updates_hex": ["0102", "0304", "0506"],
                    "min_cohort_size": 3} | changes  # fmt: skip
            text = json.dumps(body)
            answer = http(port, "/v1/secagg/aggregate", text)
            record.save(name, "secure-aggregation.aggregate", "production", text, *answer)

        aggregate("secagg-valid")
        aggregate("secagg-dotted-round", round_id="round.1")
        aggregate("secagg-too-small", masked_updates_hex=["0102", "0304"])
        aggregate("secagg-mixed-dimensions", masked_updates_hex=["0102", "0304", "05"])
        aggregate("secagg-versioned", schemaVersion="gefi.contracts.v1")
        text = json.dumps({"seed_hex": "synthetic"})
        record.save("secagg-mask", "secure-aggregation.mask", "production", text,
                    *http(port, "/v1/secagg/mask", text))  # fmt: skip

    port = free_port()
    env = {**base, "GEFI_MODE": "demo", "ZK_VERIFIER_BIND": f"127.0.0.1:{port}"}
    with service(binaries / "gefi-zk-verifier", env, port):
        client = {"schemaVersion": "gefi.contracts.v1", "publicInputsHash": A, "proofUri": "r2://synthetic/ezkl.proof"}
        aggregation = {"schemaVersion": "gefi.contracts.v1", "roundId": "round-1", "aggregateCommitment": A,
                       "cohortSize": 3, "minCohortSize": 3, "modelVersionHash": A,
                       "proofUri": "r2://synthetic/ezkl.proof"}  # fmt: skip
        numeric = next(item["value"] for item in fixtures if item["schema"] == "Request" and item["valid"])
        for name, kind, body in (
            ("verifier-v1-client", "client-update", client),
            ("verifier-v1-client-version", "client-update", client | {"schemaVersion": "gefi.contracts.v2"}),
            ("verifier-v1-client-claims-verified", "client-update", client | {"verified": True}),
            ("verifier-v1-aggregation", "aggregation", aggregation),
            ("verifier-v1-aggregation-dotted-round", "aggregation", aggregation | {"roundId": "round.1"}),
            ("verifier-v1-aggregation-below-minimum", "aggregation", aggregation | {"cohortSize": 1}),
        ):
            answer = http(port, f"/v1/verify/{kind}", json.dumps(body))
            record.save(name, f"zk-verifier.v1.{kind}", "production", body, *answer)
        for name, body in (
            ("verifier-v2-unconfigured", numeric),
            ("verifier-v2-relation", numeric | {"relation": "private-round-1"}),
            ("verifier-v2-version", numeric | {"schemaVersion": "gefi.contracts.v1"}),
        ):
            answer = http(port, "/v2/verify/numeric-statement", json.dumps(body))
            record.save(name, "zk-verifier.v2.numeric-statement", "production", body, *answer)


def research(record, binaries, fixtures):
    """A genuine proof over public synthetic numbers, admitted by a stand-in for the product's admission service."""
    admissions, port, service_token, broker_token = {}, free_port(), secrets.token_hex(32), secrets.token_hex(32)

    class Broker(BaseHTTPRequestHandler):
        def do_GET(self):
            found = admissions.get(self.path.rpartition("/")[2])
            allowed = self.headers.get("authorization") == f"Bearer {broker_token}"
            body = json.dumps(found).encode() if found and allowed else b"{}"
            self.send_response(200 if found and allowed else 404)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    broker = HTTPServer(("127.0.0.1", 0), Broker)
    threading.Thread(target=broker.serve_forever, daemon=True).start()
    env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")} | {
        "GEFI_GENUINE_VERIFIER_MODE": "research_loopback", "ZK_VERIFIER_BIND": f"127.0.0.1:{port}",
        "GEFI_VERIFIER_SERVICE_TOKEN": service_token, "GEFI_VERIFIER_BROKER_TOKEN": broker_token,
        "GEFI_VERIFIER_BROKER_URL": f"http://127.0.0.1:{broker.server_port}/", "GEFI_VERIFIER_SOURCE_REVISION": PIN,
    }  # fmt: skip
    with service(binaries / "gefi-zk-verifier", env, port):
        request = copy.deepcopy(next(i["value"] for i in fixtures if i["schema"] == "Request" and i["valid"]))
        key = json.loads(http(port, "/v2/key-context", token=service_token)[1])
        proved = http(port, "/v2/prove/numeric-statement", json.dumps(request["statement"]), service_token)
        request["proof"] = json.loads(proved[1])
        now = datetime.now(UTC)
        request["deadlineAt"] = (now + timedelta(seconds=240)).strftime("%Y-%m-%dT%H:%M:%SZ")
        expires = (now + timedelta(seconds=280)).strftime("%Y-%m-%dT%H:%M:%SZ")
        proof = base64.b64decode(request["proof"]["bytes"])
        request["expected"]["key"] = key
        request["expected"]["proofArtifact"]["sha256"] = hashlib.sha256(proof).hexdigest()

        def verify(name, change=lambda body: None, admit=True, key_of=lambda key: key):
            body = copy.deepcopy(request)
            body["requestId"] = body["expected"]["admissionContextId"] = name
            admission = {"requestId": name, "expected": copy.deepcopy(body["expected"]),
                         "admissionExpiresAt": expires, "activeKey": key_of(copy.deepcopy(key))}  # fmt: skip
            change(body)
            if admit == "after":
                admission["expected"] = copy.deepcopy(body["expected"])
            if admit:
                admissions[name] = admission
            answer = http(port, "/v2/verify/numeric-statement", json.dumps(body), service_token)
            facts = {"round_id": "round-a", "admission": json.dumps(admission) if admit else None}
            record.save(name, "zk-verifier.v2.numeric-statement", "research", body, *answer, trusted=facts)

        def other_round(body):
            body["expected"]["application"]["roundId"] = "round-b"

        def other_statement(body):
            body["statement"]["output"] = "10"

        def other_proof(body):
            changed = proof[64:] + proof[:64]
            body["proof"]["bytes"] = base64.b64encode(changed).decode()

        def rejected_proof(body):
            other_proof(body)
            body["expected"]["proofArtifact"]["sha256"] = hashlib.sha256(proof[64:] + proof[:64]).hexdigest()

        verify("verifier-v2-genuine")
        verify("verifier-v2-wrong-round", other_round)
        verify("verifier-v2-no-approval", admit=False)
        verify("verifier-v2-no-key", key_of=lambda _: None)
        verify("verifier-v2-changed-statement", other_statement)
        verify("verifier-v2-changed-proof", other_proof)
        verify("verifier-v2-rejected-proof", rejected_proof, admit="after")
    broker.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("--platform", "--binaries", "--out"):
        parser.add_argument(name, type=Path, required=True)
    args = parser.parse_args()
    scratch = args.binaries / "gefi-model-capture"
    scratch.mkdir(exist_ok=True)
    fixtures = json.loads((args.platform / "contracts/v2/fixtures.json").read_text())
    record = Recorder(args.out)
    commands(record, args.platform / "services", scratch)
    unconfigured(record, args.binaries, fixtures)
    research(record, args.binaries, fixtures)


if __name__ == "__main__":
    main()
