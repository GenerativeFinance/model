"""The scripted host and the examples that other programs build on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from inference.test_runtime import BINDINGS, ROOT, TS, ask
from inference.test_select import refuses

from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.llama_cpp import LlamaCppBackend
from gefi_model.adapters.inference.mlx import MlxBackend
from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling.canon import Record, check_seal, strict_loads
from gefi_model.adapters.inference.session import Backend
from gefi_model.cli import main
from gefi_model.routing import engine, rehearsal, runtime, specialists

STORED = strict_loads((ROOT / "eval/routes/specialist-examples.json").read_bytes())
EXAMPLES = {item["name"]: item for item in STORED["examples"]}
DISPATCH = strict_loads((ROOT / "eval/routes/dispatch-cases.json").read_bytes())


def outcomes(name: str) -> list[Any]:
    return [(a["route_id"], a["outcome"]) for a in EXAMPLES[name]["result"]["attempts"]]


def test_the_committed_examples_follow_from_the_code(tmp_path: Path) -> None:
    assert rehearsal.examples(tmp_path, BINDINGS) == STORED, "run `gefi-model inference rehearse` again"


@pytest.mark.parametrize("name", EXAMPLES)
def test_every_example_checks_and_qualifies_nothing(name: str) -> None:
    item = EXAMPLES[name]
    asked, result = item["request"], item["result"]
    of = BINDINGS[asked["specialist_id"], asked["version"]]
    runtime.verify(result, asked, of)
    assert (result["integration"], result["qualified"]) == ("mock", False)
    for reason in (a["outcome"] for a in result["attempts"] if a["outcome"] != "completed"):
        assert classify(reason).known, reason


def test_the_examples_cover_every_area_and_every_state() -> None:
    asked = {(item["request"]["specialist_id"], item["request"]["version"]) for item in EXAMPLES.values()}
    assert asked == set(BINDINGS)
    assert {item["result"]["state"] for item in EXAMPLES.values()} == set(runtime.STATES)


def test_the_examples_end_as_their_names_say() -> None:
    state = {name: item["result"]["state"] for name, item in EXAMPLES.items()}
    assert (state["finance-figure-asked"], outcomes("finance-figure-asked")) == ("calculation", [])
    assert outcomes("finance-figure-invented") == [("first", "value_figure_stated_by_model")]
    assert outcomes("model-input-invented") == [("first", "tool_argument_figure_not_given")]
    assert outcomes("tool-not-granted") == [("first", "tool_call_without_tools")]
    assert outcomes("second-model-answers") == [("first", "transport_interrupted"), ("second", "completed")]
    assert outcomes("same-model-again") == [("first", "transport_interrupted"), ("first", "completed")]
    assert outcomes("allowance-spent") == [("first", "budget_exceeded:model_tokens")]
    assert (state["knowledge-missing"], outcomes("knowledge-missing")) == ("abstained", [])
    assert (state["research-claim"], state["model-proposal"], state["stopped"]) == (
        "completed",
        "proposed",
        "cancelled",
    )


def test_a_host_takes_a_backend_of_ones_own_and_refuses_a_real_model(tmp_path: Path) -> None:
    host = rehearsal.RehearsalHost(tmp_path, BINDINGS, {"only": MockBackend([{"text": "fine"}])})
    result = host.runtime.run(ask())
    assert (result["state"], result["model"]["route_id"]) == ("completed", "only")
    host.sessions["only"].backend.measurement = "measured"
    assert host.runtime.run(ask())["state"] == "abstained"
    assert rehearsal.RehearsalHost(tmp_path / "none", BINDINGS, {}).runtime.run(ask())["reasons"] == ["no_routes"]


def test_unknown_specialists_have_no_example(tmp_path: Path) -> None:
    refuses("specialist_unknown", rehearsal.examples, tmp_path, {("other", "1"): TS})


def test_the_command_writes_the_examples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    out = tmp_path / "examples.json"
    assert main(["inference", "rehearse", "--out", str(out)]) == 0
    assert check_seal(strict_loads(out.read_bytes()), rehearsal.SCHEMA) == STORED


# What is registered


def test_every_registered_specialist_can_be_reached_and_served() -> None:
    """A binding that no dispatcher case names, or whose kind of work no router knows, would be there for nothing."""
    named = {case["expected"] for case in DISPATCH["cases"]}
    for (name, _), of in BINDINGS.items():
        task, _ = engine.SKILLS[of["skill"]]
        assert task == "chat"
        assert name in named or of["area"] == "financial-model", name
        assert set(of["tools"]) <= {
            "read_file",
            "search_code",
            "propose_patch",
            "propose_calculation",
            "cf_inspect",
            "cf_plan",
        }, "a tool that acts must never be declared"


def test_every_runtime_serves_the_same_interface() -> None:
    wanted = {name for name in vars(Backend) if not name.startswith("_")}
    for backend in (MockBackend, LlamaCppBackend, MlxBackend):
        assert wanted <= set(dir(backend)), backend


def test_the_readiness_of_the_registered_set(tmp_path: Path) -> None:
    host = rehearsal.RehearsalHost(tmp_path, BINDINGS, {"only": [{"text": "fine"}]})
    found: Record = host.runtime.readiness(project="acme", connect=True)
    assert {row["state"] for row in found["specialists"].values()} == {"rehearsal"}
    assert found["ready"] == []
    assert specialists.readiness(BINDINGS.values(), {}, rehearsal.NOW).keys() == found["specialists"].keys()
