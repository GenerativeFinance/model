"""The job reliability and release evidence profile."""

import ast
import json
import os
import random
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from isolation.jobs import CASES, FOLDER, trace
from pydantic import ValidationError

from gefi_model.canonical import sha256_hex
from gefi_model.cli import main
from gefi_model.contracts import Integration
from gefi_model.profiles.operations import release, replay
from gefi_model.profiles.operations.release import ReleaseEvidence, pnpm_packages, review_release, scan_workflow
from gefi_model.profiles.operations.trace import AUTHORITY, NEEDS, Action, Authority, JobReview, JobTrace

Json = dict[str, Any]
CLONE = os.environ.get("GEFI_MODEL_PRODUCT_REPO") or None
RANDOM = os.environ.get("GEFI_MODEL_JOB_TRACES") or None
CAPTURED = sorted((FOLDER / "captured").glob("*.json"))
CLEAN = FOLDER / "releases" / "clean.json"


def load(path: Path) -> JobTrace:
    return JobTrace.model_validate_json(path.read_bytes())


def codes(result: JobReview) -> tuple[list[str], list[str]]:
    return (
        [note.code + (f":{note.rule}" if note.rule else "") for note in result.findings],
        sorted(note.code for note in result.uncertainties),
    )


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case(case: Json) -> None:
    result = replay.review(trace(case))
    findings, unknown = codes(result)
    assert result.verdict == case["verdict"]
    if case.get("any"):
        assert set(case["findings"]) <= set(findings)
        assert set(case["open"]) <= set(unknown)
    else:
        assert (findings, unknown) == (case["findings"], sorted(case["open"]))
    if "result" in case:
        got = [result.stage, result.deliveries, result.settlements, result.recorded_cost, result.adjustments]
        assert got == case["result"]
    assert result.integration is Integration.MOCK
    assert not result.qualifies
    assert not any(proposal.executed for proposal in result.proposals)


def test_the_cases_cover_every_capture_and_have_their_own_names() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES)
    assert {case["base"] for case in CASES if case["id"] == case["base"]} == {path.stem for path in CAPTURED}


@pytest.mark.parametrize("path", CAPTURED, ids=[path.stem for path in CAPTURED])
def test_the_order_in_the_file_changes_nothing(path: Path) -> None:
    source = load(path)
    expected = replay.review(source).model_dump(exclude={"trace_digest"})
    for seed in range(5):
        events = list(source.events)
        random.Random(seed).shuffle(events)  # noqa: S311
        shuffled = source.model_copy(update={"events": tuple(events)})
        assert replay.review(shuffled).model_dump(exclude={"trace_digest"}) == expected


@pytest.mark.parametrize("path", CAPTURED, ids=[path.stem for path in CAPTURED])
def test_the_rules_give_the_answer_of_the_real_coordinator(path: Path) -> None:
    """A recorded refusal must not hide a difference, so each one is replayed as if it had been accepted."""
    source = load(path)
    assert not replay.review(source).findings
    for event in source.events:
        if event.source is Authority.DATABASE and event.outcome != "accepted":
            changes: Json = {"outcome": "accepted"}
            if event.action is Action.CLAIM:
                changes |= {"attempt": "other", "fence": 1}
            changed = event.model_copy(update=changes)
            events = tuple(changed if item is event else item for item in source.events)
            result = replay.review(source.model_copy(update={"events": events}))
            notes = [*result.findings, *result.uncertainties]
            known = {"accepted_despite_rule", "evidence_missing"}
            if event.outcome == "storage_unavailable":
                known = {"evidence_missing"}
            assert any(note.event_id == event.event_id and note.code in known for note in notes), event


@pytest.mark.skipif(RANDOM is None, reason="random traces need capture.mts and a local PostgreSQL")
def test_random_command_sequences_agree_with_the_real_coordinator() -> None:
    paths = sorted(Path(RANDOM or "").glob("random-*.json"))
    assert paths
    for path in paths:
        result = replay.review(load(path))
        assert not result.findings, path.name
        assert "evidence_missing" not in codes(result)[1], path.name


def test_retries_leave_one_delivery_one_settlement_and_every_cost() -> None:
    result = replay.review(load(FOLDER / "captured" / "lease-loss.json"))
    assert (result.deliveries, result.settlements, result.accepted_receipt) == (1, 1, "lease-loss-r2")
    assert [(item.cost, item.receipt) for item in result.attempts] == [(200, None), (500, "lease-loss-r2")]
    assert result.recorded_cost == 700
    repeated = replay.review(load(FOLDER / "captured" / "repeated-delivery.json"))
    assert (repeated.deliveries, repeated.settlements, len(repeated.attempts), repeated.recorded_cost) == (1, 1, 1, 700)
    late = replay.review(load(FOLDER / "captured" / "late-cost.json"))
    assert (late.settlements, late.recorded_cost, late.adjustments) == (1, 900, 30)


def test_a_row_without_its_bytes_is_no_delivery() -> None:
    case = next(case for case in CASES if case["id"] == "output-removed")
    result = replay.review(trace(case))
    assert (result.stage, result.accepted_receipt, result.deliveries) == ("completed", "clean-r1", 0)
    assert "restore_object" in [item.action for item in result.proposals]


def test_an_unknown_cost_is_null_and_not_zero() -> None:
    case = next(case for case in CASES if case["id"] == "still-running")
    assert [item.cost for item in replay.review(trace(case)).attempts] == [None]


def test_every_action_has_one_authority_a_rule_and_its_fields() -> None:
    assert set(AUTHORITY) == set(NEEDS) == set(Action)
    assert set(replay.RULES) == {action for action, owner in AUTHORITY.items() if owner is Authority.DATABASE}
    kinds = {step.authority: step.kind for path in CAPTURED for step in replay.review(load(path)).timeline}
    assert kinds[Authority.DATABASE] == "state_decision"
    assert kinds[Authority.OBJECTS] == "object_availability"
    assert kinds[Authority.SUPERVISOR] == kinds[Authority.QUEUE] == "outside_fact"


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["events"].append(d["events"][0]),
        lambda d: d["events"][1].pop("amount"),
        lambda d: d["events"][4].pop("fence"),
        lambda d: d["events"][1].update(amount=15.5),
        lambda d: d["events"][1].update(currency="usd"),
        lambda d: d["events"][1].update(note="x"),
        lambda d: d.update(events=[]),
        lambda d: d.update(source_revisions=["main"]),
    ],
)
def test_a_malformed_trace_is_refused(change: Any) -> None:
    data = json.loads((FOLDER / "captured" / "clean.json").read_text())
    change(data)
    with pytest.raises(ValidationError):
        JobTrace.model_validate_json(json.dumps(data))


# Release evidence


def evidence(change: Any = None) -> ReleaseEvidence:
    data = json.loads(CLEAN.read_text())
    if change:
        change(data)
    return ReleaseEvidence.model_validate_json(json.dumps(data))


def rewrite(old: str, new: str) -> Any:
    """Changes the workflow, and says that a person reviewed the change."""

    def change(data: Json) -> None:
        text = data["workflow"]["text"]
        assert old in text
        data["workflow"]["text"] = text.replace(old, new)
        found = sha256_hex(data["workflow"]["text"].encode())
        data["workflow"]["reviewed_digest"] = data["provenance"][0]["workflow_digest"] = found

    return change


PIN = "actions/checkout@" + "1" * 40 + " # v7.0.1"
IMAGE = "postgres:17@sha256:" + "5" * 64
RELEASES: list[tuple[str, Any, list[str], list[str]]] = [
    ("clean", None, [], []),
    ("action-by-tag", rewrite(PIN, "actions/checkout@v7 # v7.0.1"), ["action_not_pinned"], []),
    ("action-by-short-commit", rewrite(PIN, "actions/checkout@1111111 # v7.0.1"), ["action_not_pinned"], []),
    ("action-without-version", rewrite(PIN, "actions/checkout"), ["action_not_pinned"], []),
    ("action-on-next-line", rewrite("uses: " + PIN, "uses: >-\n  actions/checkout@v7"), ["action_not_pinned"], []),
    ("action-quoted", rewrite("uses: " + PIN, '"uses": "actions/checkout@v7"'), ["action_not_pinned"], []),
    ("action-in-braces", rewrite("- uses: " + PIN, "- {uses: actions/checkout@v7}"), ["action_not_pinned"], []),
    ("action-image-by-tag", rewrite(PIN, "docker://alpine:3"), ["action_not_pinned"], []),
    ("action-image-by-digest", rewrite(PIN, "docker://alpine@sha256:" + "6" * 64), [], []),
    ("action-unknown-commit", rewrite("1" * 40, "2" * 40), ["action_pin_unknown"], []),
    ("action-other-version", rewrite("# v7.0.1", "# v7.0.2"), ["action_version_differs"], []),
    ("action-no-comment", rewrite(" # v7.0.1", ""), ["action_version_differs"], []),
    ("image-by-tag", rewrite(IMAGE, "postgres:17"), ["image_not_pinned"], []),
    ("install-may-change", rewrite(" --frozen-lockfile", ""), ["install_not_frozen"], []),
    ("install-says-no", rewrite("--frozen-lockfile", "--frozen-lockfile=false"), ["install_not_frozen"], []),
    ("workflow-changed", lambda d: d["workflow"].update(text=d["workflow"]["text"] + "\n"),
     ["workflow_changed", "provenance_differs"], []),
    ("workflow-unreviewed", lambda d: d["workflow"].update(reviewed_digest=None),
     ["provenance_differs", "claim_not_supported"], ["workflow_not_reviewed"]),
    ("dependency-tampered", lambda d: d["locks"][0]["candidate"][0].update(integrity="sha512-CCCC"),
     ["dependency_tampered"], []),
    ("dependency-added", lambda d: d["locks"][0]["candidate"].append({"name": "new@1.0.0", "integrity": "sha512-D"}),
     ["dependency_not_reviewed"], []),
    ("dependency-twice", lambda d: d["locks"][0]["candidate"].append(d["locks"][0]["candidate"][0]),
     ["dependency_listed_twice"], []),
    ("lock-empty", lambda d: d["locks"][0].update(candidate=[]),
     ["sbom_component_unlocked", "claim_not_supported"], ["lock_unreadable"]),
    ("lock-missing", lambda d: d.update(locks=[]),
     ["sbom_component_unlocked", "claim_not_supported"], ["lock_missing"]),
    ("digest-missing", lambda d: d["artifacts"][0].update(digest=None), ["claim_not_supported"], ["digest_missing"]),
    ("provenance-missing", lambda d: d.update(provenance=[]), ["claim_not_supported"], ["provenance_missing"]),
    ("provenance-other-bytes", lambda d: d["provenance"][0].update(artifact_digest="c" * 64),
     ["provenance_differs"], []),
    ("provenance-other-source", lambda d: d["provenance"][0].update(source_revision="c" * 40),
     ["provenance_differs"], []),
    ("provenance-other-workflow", lambda d: d["provenance"][0].update(workflow_path="other.yml"),
     ["provenance_differs"], []),
    ("provenance-other-text", lambda d: d["provenance"][0].update(workflow_digest="c" * 64),
     ["provenance_differs"], []),
    ("sbom-missing", lambda d: d.update(sboms=[]), ["claim_not_supported"], ["sbom_missing"]),
    ("sbom-of-other-build", lambda d: d["sboms"][0].update(artifact_digest="c" * 64), ["sbom_differs"], []),
    ("sbom-of-other-source", lambda d: d["sboms"][0].update(source_revision="c" * 40), ["sbom_differs"], []),
    ("sbom-extra", lambda d: d["sboms"][0].update(components=["zod@4.6.8"]), ["sbom_component_unlocked"], []),
    ("location-missing", lambda d: d.update(location=None), [], ["location_missing"]),
    ("location-unapproved", lambda d: d["location"].update(approved_region=None), [], ["location_missing"]),
    ("location-unsigned", lambda d: d["location"].update(approval=None), [], ["location_missing"]),
    ("location-differs", lambda d: d["location"].update(region="us"), ["location_differs"], []),
    ("recovery-local", lambda d: d["recovery"][0].update(kind="local_exercise"),
     ["claim_not_supported"], ["recovery_not_measured"]),
    ("recovery-unmeasured", lambda d: d["recovery"][0].update(data_loss_seconds=None),
     ["claim_not_supported"], ["recovery_not_measured"]),
    ("recovery-of-other-source", lambda d: d["recovery"][0].update(source_revision="c" * 40),
     ["claim_not_supported"], ["recovery_not_measured"]),
    ("claims-live", lambda d: d.update(claims=["live_parity"]), ["claim_not_supported"], []),
    ("claims-ready", lambda d: d.update(claims=["production_ready"]), ["claim_not_supported"], []),
    ("claims-deployed", lambda d: d.update(claims=["deployed"]), ["claim_not_supported"], []),
]  # fmt: skip


@pytest.mark.parametrize(("change", "wrong", "missing"), [r[1:] for r in RELEASES], ids=[r[0] for r in RELEASES])
def test_release(change: Any, wrong: list[str], missing: list[str]) -> None:
    result = review_release(evidence(change))
    found = [note.code for note in result.findings]
    if "claim_not_supported" not in wrong:
        found = [code for code in found if code != "claim_not_supported"]
    assert (found, [note.code for note in result.missing]) == (wrong, missing)
    assert result.statement == ("no_positive_statement" if wrong or missing else "complete_for_review")
    assert result.deployment == "defined_only"
    assert not {"live_parity", "production_ready", "deployed"} & set(result.supported_claims)


def deployed(*kinds: str, **change: Any) -> Any:
    def apply(data: Json) -> None:
        row = {"artifact": "api", "source_revision": "a" * 40, "artifact_digest": "b" * 64} | change
        data["deployments"] = [{"kind": kind} | row for kind in kinds]
        data["claims"] = ["deployed"]

    return apply


@pytest.mark.parametrize(
    ("change", "state", "supported"),
    [
        (deployed(), "nothing_recorded", False),
        (deployed("definition"), "defined_only", False),
        (deployed("definition", "plan"), "planned_only", False),
        (deployed("plan", "applied"), "apply_recorded", False),
        (deployed("applied", "readback"), "readback_recorded", True),
        (deployed("readback", artifact_digest=None), "nothing_recorded", False),
        (deployed("readback", artifact_digest="c" * 64), "nothing_recorded", False),
        (deployed("readback", source_revision="c" * 40), "nothing_recorded", False),
        (deployed("readback", artifact="web"), "nothing_recorded", False),
    ],
)
def test_only_a_matching_read_back_shows_a_deployment(change: Any, state: str, supported: bool) -> None:
    result = review_release(evidence(change))
    assert result.deployment == state
    assert ("deployed" in result.supported_claims) is supported
    found = [note.code for note in result.findings]
    assert ("claim_not_supported" in found) is not supported
    old = any(item.kind == "readback" for item in evidence(change).deployments) and not supported
    assert ("deployment_differs" in found) is old
    assert ("propose_rollback" in [item.action for item in result.proposals]) is old


def test_a_read_back_needs_a_digest_on_the_candidate_too() -> None:
    def change(data: Json) -> None:
        deployed("readback", artifact_digest=None)(data)
        data["artifacts"][0]["digest"] = None

    assert review_release(evidence(change)).deployment == "nothing_recorded"


def test_pnpm_lock_packages() -> None:
    text = (
        "packages:\n\n  '@types/node@22.1.0':\n    resolution: {integrity: sha512-Aa+/=}\n    engines: {}\n\n"
        "  zod@4.6.7:\n    resolution: {integrity: sha512-Bb==}\n\nsnapshots:\n\n  zod@4.6.7: {}\n"
    )
    assert [(p.name, p.integrity) for p in pnpm_packages(text)] == [
        ("@types/node@22.1.0", "sha512-Aa+/="),
        ("zod@4.6.7", "sha512-Bb=="),
    ]


def test_commands(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["job-review", str(FOLDER / "captured" / "over-budget.json")]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "incomplete"
    case = next(case for case in CASES if case["id"] == "stale-publish-accepted")
    path = tmp_path / "trace.json"
    path.write_text(trace(case).model_dump_json())
    assert main(["job-review", str(path)]) == 1
    assert main(["release-review", str(CLEAN)]) == 0
    path.write_text(evidence(lambda d: d.update(location=None)).model_dump_json())
    assert main(["release-review", str(path)]) == 1


def test_the_profile_has_no_way_to_reach_or_change_anything() -> None:
    """No process, socket, HTTP or file access, and no command that applies something."""
    allowed = {"__future__", "collections", "copy", "dataclasses", "enum", "re", "typing", "pydantic", "gefi_model"}
    for path in Path(release.__file__).parent.glob("*.py"):
        tree = ast.parse(path.read_text())
        names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        assert {name.split(".")[0] for name in names} <= allowed
        calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        assert not calls & {"open", "eval", "exec", "__import__", "compile", "getattr_static"}


# Against the pinned product source


def show(revision: str, path: str) -> str:
    command = ["git", "-C", CLONE or "", "show", f"{revision}:{path}"]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


@pytest.mark.skipif(CLONE is None, reason="needs a clone of the product repository")
def test_cited_lines_are_at_their_revisions() -> None:
    sources = json.loads((FOLDER / "sources.v1.json").read_text())["sources"]
    assert len(sources) == len({item["id"] for item in sources})
    for item in sources:
        assert item["quote"] in show(item["commit"], item["path"]).splitlines()[item["line"] - 1], item["id"]


@pytest.mark.skipif(CLONE is None, reason="needs a clone of the product repository")
def test_the_scan_on_the_pinned_workflows() -> None:
    pin = json.loads((FOLDER / "sources.v1.json").read_text())["pin"]
    recorded = json.loads(show(pin, "platform/ci/action-pins.json"))["actions"]
    pins = tuple(
        release.Pin(action=action, version=version, commit=commit)
        for action, versions in recorded.items()
        for version, commit in versions.items()
    )
    listing = ["git", "-C", CLONE or "", "ls-tree", "-r", "--name-only", pin, ".github/workflows"]
    paths = subprocess.run(listing, check=True, capture_output=True, text=True).stdout.split()
    found = {(Path(p).name, note.code) for p in paths for note in scan_workflow(show(pin, p), pins)}
    assert {name for name, code in found if code == "image_not_pinned"} >= {"platform-dependency-security.yml"}
    assert not [item for item in found if item[1].startswith("action_")]
    lock = show(pin, "platform/pnpm-lock.yaml")
    keys = re.findall(r"^    resolution: ", lock, re.MULTILINE)
    assert len(pnpm_packages(lock)) == len(keys) > 100
