"""The shared port, the CLI and the link from routes to Session 5's qualification receipts."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference.backend import LocalInference
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.cli import main
from gefi_model.contracts import Integration, QualificationReceipt, ResourceBudget
from gefi_model.ports import InferenceBackend, InferenceRequest, RetrievedSource
from gefi_model.routing.retrieval import rerank_sources
from gefi_model.routing.store import check_qualification


def budget(**changes: Any) -> ResourceBudget:
    base = {
        "wall_seconds": 60,
        "cpu_seconds": 60,
        "memory_mb": 1024,
        "disk_mb": 0,
        "max_processes": 1,
        "output_bytes": 1000,
        "tool_calls": 0,
        "model_tokens": 2000,
        "max_attempts": 1,
    }
    return ResourceBudget(**{**base, **changes})


def ask(prompt: bytes = b"Explain.", **changes: Any) -> InferenceRequest:
    return InferenceRequest(prompt=prompt, max_output_tokens=16, seed=1, budget=budget(**changes))


@pytest.fixture
def backend() -> Iterator[LocalInference]:
    with tempfile.TemporaryDirectory() as folder:
        session = s.session(folder, script=[{"text": "Because it is mocked."}] * 4)
        session.load()
        yield LocalInference(session)
        session.unload()


def test_port_and_identity(backend: LocalInference) -> None:
    port: InferenceBackend = backend  # mypy checks the shape
    assert port.integration is Integration.MOCK
    reply = backend.generate(ask())
    assert reply.text == "Because it is mocked."
    assert reply.model == backend.describe()
    assert reply.model.weights_digest == backend.session.profile["weight_digest"]


@pytest.mark.parametrize(
    ("reason", "changes"),
    [
        ("budget_exceeded:wall_seconds", {"wall_seconds": 1}),
        ("budget_exceeded:model_tokens", {"model_tokens": 16}),
        ("budget_exceeded:output_bytes", {"output_bytes": 3}),
        ("prompt_not_utf8", {"prompt": b"\xff"}),
    ],
)
def test_caller_budget_is_enforced(backend: LocalInference, reason: str, changes: Any) -> None:
    with pytest.raises(Refusal) as caught:
        backend.generate(ask(**changes))
    assert caught.value.reason == reason
    assert caught.value.code == reason.split(":")[0]


def receipt(**changes: Any) -> QualificationReceipt:
    return s.qualification(s.sha("profile"), **changes)


def test_route_needs_an_independent_qualification_of_the_same_profile() -> None:
    route, evidence = {"profile_digest": s.sha("profile")}, {"expires_at": "2027-01-15T00:00:00Z"}
    suite, start = s.sha("suite"), "2026-12-20T00:00:00Z"
    check_qualification(route, evidence, receipt(), suite, start)
    blocked = {"outcome": "inconclusive", "blockers": [{"code": "too_few", "message": "Too few.", "retryable": False}]}
    cases: Any = [
        ("route_qualification_missing", evidence, None),
        ("route_not_qualified", evidence, receipt(**blocked)),
        ("route_evidence_outlives_qualification", {"expires_at": "2027-02-01T00:00:00Z"}, receipt()),
    ]
    for reason, proof, item in cases:
        with pytest.raises(Refusal, match=reason):
            check_qualification(route, proof, item, suite, start)
    with pytest.raises(Refusal, match="route_qualification_for_other_subject"):
        check_qualification({"profile_digest": s.sha("other")}, evidence, receipt(), suite, start)
    with pytest.raises(Refusal, match="route_qualification_for_other_suite"):
        check_qualification(route, evidence, receipt(), s.sha("other suite"), start)
    with pytest.raises(Refusal, match="route_qualification_for_other_suite"):
        check_qualification(route, evidence, receipt(), None, start)
    with pytest.raises(Refusal, match="route_qualification_not_yet_valid"):
        check_qualification(route, evidence, receipt(), suite, "2026-12-19T00:00:00Z")


class Shortest:
    identity, evidence_class = s.sha("shortest"), "synthetic"

    def rerank(self, query: str, documents: Any) -> list[int]:
        return [-len(text) for text in documents]


def source(text: str) -> RetrievedSource:
    reference: Any = SimpleNamespace(reference_id=text)
    return RetrievedSource(reference=reference, content=text.encode())


def test_sources_are_reordered_with_their_citations() -> None:
    items = tuple(source("x" * (30 - i)) for i in range(25))
    result = rerank_sources("q", items, Shortest())
    assert result[:20] == tuple(reversed(items[:20]))
    assert result[20:] == items[20:]
    assert rerank_sources("q", (), Shortest()) == ()


def test_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEFI_MODEL_PRODUCT_REPO", raising=False)
    monkeypatch.chdir(tmp_path)
    assert main(["inference", "probe", "--label", "ci"]) == 0
    assert json.loads(capsys.readouterr().out)["evidence_class"] == "observed"
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "a.gguf").write_bytes(b"weights")
    out = tmp_path / "files.json"
    assert main(["inference", "files", str(tmp_path / "model"), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["files"][0]["sha256"] == s.sha("weights")
    capsys.readouterr()
    assert main(["inference", "retrieval", "tasks.json"]) == 1
    assert "product_repo_not_configured" in capsys.readouterr().err
