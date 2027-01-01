"""The versioned consumer boundary, including the host authority seam."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from gefi_model.canonical import digest, strict_loads
from gefi_model.contracts import ContractRegistry, EvidenceClass, Integration
from gefi_model.controller.chart_rehearsal import NOW
from gefi_model.controller.chart_workflow import PlatformChartReply
from gefi_model.controller.platform_read import (
    AvailabilityDisplay,
    ChartDisplay,
    ChartRead,
    ErrorCode,
    EvaluationDisplay,
    EvaluationRead,
    PlatformActor,
    PlatformGrant,
    PlatformReadReply,
    PlatformReadRequest,
    PlatformSourceRead,
    ResearchDisplay,
    ResearchRead,
    platform_read,
)
from gefi_model.controller.platform_rehearsal import ACTOR, REVISION, PlatformFixture
from gefi_model.errors import ContractError
from gefi_model.science.capabilities import CAPABILITIES, CapabilityMatrix


class Host(PlatformFixture):
    def __init__(self, *, saved: bool = False) -> None:
        super().__init__(saved=saved)
        self.grants: list[float] = []
        self.reads: list[float] = []
        self.allowed = True
        self.mode = Integration.MOCK
        self.revision = REVISION
        self.expires = "2026-03-03T00:00:00Z"
        self.on_read: Callable[[], None] = lambda: None
        self.transform: Callable[[PlatformSourceRead], PlatformSourceRead | None] = lambda source: source

    def authorize(self, actor: PlatformActor, request: PlatformReadRequest, *, deadline: float) -> PlatformGrant | None:
        self.grants.append(deadline)
        grant = super().authorize(actor, request, deadline=deadline)
        if grant is None or not self.allowed:
            return None
        return grant.model_copy(
            update={"expires_at": self.expires, "integration": self.mode, "revision": self.revision}
        )

    def read(self, grant: PlatformGrant, request: PlatformReadRequest, *, deadline: float) -> PlatformSourceRead | None:
        self.reads.append(deadline)
        self.on_read()
        source = super().read(grant, request, deadline=deadline)
        return self.transform(source) if source is not None else None


def redacted(reply: PlatformReadReply, code: ErrorCode) -> None:
    assert reply.error == code
    assert (reply.subject, reply.integration, reply.result) == (None, None, None)
    assert reply.cache_control == "private, no-store"
    assert reply.authorizes is False


@pytest.mark.parametrize("kind", ["chart", "saved-chart", "research", "availability", "evaluation"])
def test_scoped_fixture_has_versioned_repeatable_wire_reply(kind: str) -> None:
    host = Host(saved=kind == "saved-chart")
    request = host.example("chart" if kind == "saved-chart" else kind)
    parsed = ContractRegistry((PlatformReadRequest,)).parse(request.canonical())
    assert parsed == request
    reply = platform_read(request, ACTOR, host, now=lambda: NOW)
    assert reply == platform_read(request, ACTOR, host, now=lambda: NOW)
    assert ContractRegistry((PlatformReadReply,)).parse(reply.canonical()) == reply
    assert reply.subject == request.subject
    assert not reply.authorizes
    assert reply.integration == Integration.MOCK
    match reply.result:
        case ChartDisplay(answer=chart):
            assert chart.reply.evidence
            assert chart.locations
            assert chart.reply.source == host.chart.example.origin
        case ResearchDisplay(status="disputed", findings=(finding,)):
            assert finding.level == "interpretation"
            assert {citation.role for citation in finding.citations} == {"support", "counterevidence"}
        case AvailabilityDisplay(rows=rows):
            assert {row.capability for row in rows} == set(CAPABILITIES)
            assert all(row.status == "disabled" for row in rows)
            assert not host.chart.reads
        case EvaluationDisplay(state="synthetic") as evidence:
            assert evidence.receipt is None
            assert evidence.evidence_class is EvidenceClass.DEMO
            assert evidence.measurements
            assert evidence.measurements.safe_coverage
            assert evidence.measurements.safe_coverage.denominator == 1
        case _:
            pytest.fail(f"unexpected {kind} result")


@pytest.mark.parametrize("field", ["tenant", "project", "purpose", "principal"])
def test_foreign_sessions_are_denied_before_any_source_read(field: str) -> None:
    host = Host()
    request = host.example("research")
    actor = ACTOR.model_copy(update={field: "foreign"})
    redacted(platform_read(request, actor, host, now=lambda: NOW), "scope_denied")
    assert len(host.grants) == 1
    assert not host.reads


@pytest.mark.parametrize("kind", ["chart", "research", "availability", "evaluation"])
@pytest.mark.parametrize("change", ["consent", "revision", "expiry"])
def test_authority_changes_while_loading_withhold_all_response_data(kind: str, change: str) -> None:
    host = Host()
    request = host.example(kind)
    assert platform_read(request, ACTOR, host, now=lambda: NOW).status == "ok"

    def withdraw() -> None:
        if change == "consent":
            host.allowed = False
        elif change == "revision":
            host.revision = digest("withdrawn")
        else:
            host.expires = NOW

    host.on_read = withdraw
    redacted(platform_read(request, ACTOR, host, now=lambda: NOW), "scope_denied")
    assert len(host.reads) == 2


@pytest.mark.parametrize("intent", ["forecast", "recommend", "trade"])
def test_unsupported_financial_intent_is_denied_before_retrieval(intent: str) -> None:
    host = Host()
    request = host.example("research")
    assert isinstance(request.operation, ResearchRead)
    request = request.model_copy(update={"operation": request.operation.model_copy(update={"intent": intent})})
    redacted(platform_read(request, ACTOR, host, now=lambda: NOW), "unsupported_request")
    assert not host.reads


def test_chart_unsupported_question_does_not_run_verification() -> None:
    host = Host()
    request = host.example("chart")
    assert isinstance(request.operation, ChartRead)
    chart = request.operation.request.model_copy(update={"question": "What price should I buy this at tomorrow?"})
    request = request.model_copy(update={"operation": ChartRead(request=chart)})
    redacted(platform_read(request, ACTOR, host, now=lambda: NOW), "unsupported_request")
    assert host.chart.verifications == 0


def test_missing_research_and_evaluation_remain_explicit() -> None:
    host = Host()
    request = host.example("research")
    request = request.model_copy(update={"operation": ResearchRead(question="Unknown observation", as_of=NOW)})
    research = platform_read(request, ACTOR, host, now=lambda: NOW).result
    assert isinstance(research, ResearchDisplay)
    assert research.status == "abstained"
    assert not research.findings
    request = host.example("evaluation")
    assert isinstance(request.operation, EvaluationRead)
    request = request.model_copy(update={"operation": request.operation.model_copy(update={"scope": digest("other")})})
    evaluation = platform_read(request, ACTOR, host, now=lambda: NOW).result
    assert isinstance(evaluation, EvaluationDisplay)
    assert evaluation.state == "incomplete"
    assert (evaluation.evidence_class, evaluation.measurements, evaluation.receipt) == (None, None, None)


@pytest.mark.parametrize("field", ["model_version", "product_revision", "configuration"])
def test_incompatible_product_subject_denied_without_falling_back(field: str) -> None:
    host = Host()
    request = host.example("evaluation")
    modified = request.subject.model_copy(update={field: "0" * 40 if field == "product_revision" else "0" * 64})
    redacted(
        platform_read(request.model_copy(update={"subject": modified}), ACTOR, host, now=lambda: NOW), "scope_denied"
    )
    assert not host.reads


@pytest.mark.parametrize("field", ["project", "tenant", "version", "configuration", "product_revision"])
def test_mixed_matrix_identity_is_withheld(field: str) -> None:
    host = Host()

    def change(source: PlatformSourceRead) -> PlatformSourceRead:
        assert isinstance(source.payload, CapabilityMatrix)
        binding = source.payload.specialist.model_copy(update={field: "f" * 40})
        return source.model_copy(update={"payload": source.payload.model_copy(update={"specialist": binding})})

    host.transform = change
    redacted(platform_read(host.example("availability"), ACTOR, host, now=lambda: NOW), "source_mismatch")


def test_saved_chart_result_cannot_use_another_run_origin() -> None:
    host = Host(saved=True)

    def wrong_run(source: PlatformSourceRead) -> PlatformSourceRead:
        assert isinstance(source.payload, PlatformChartReply)
        chart = source.payload.reply
        assert chart.source is not None
        changed = chart.model_copy(update={"source": chart.source.model_copy(update={"digest": digest("stale run")})})
        return source.model_copy(update={"payload": source.payload.model_copy(update={"reply": changed})})

    host.transform = wrong_run
    redacted(platform_read(host.example("chart"), ACTOR, host, now=lambda: NOW), "source_mismatch")


def test_foreign_research_binding_and_unavailable_source_are_distinct() -> None:
    host = Host()
    request = host.example("research")
    host.transform = lambda source: source.model_copy(
        update={"grant": source.grant.model_copy(update={"request_digest": digest("some other question")})}
    )
    redacted(platform_read(request, ACTOR, host, now=lambda: NOW), "source_mismatch")
    host.transform = lambda source: None
    redacted(platform_read(request, ACTOR, host, now=lambda: NOW), "source_unavailable")


def test_integrated_projection_withholds_blocked_measurements_and_old_authority() -> None:
    host = Host()
    host.mode = Integration.INTEGRATED
    request = host.example("evaluation")
    redacted(platform_read(request, ACTOR, host, now=lambda: NOW), "source_mismatch")

    def current(source: PlatformSourceRead) -> PlatformSourceRead:
        assert isinstance(source.payload, CapabilityMatrix)
        return source.model_copy(update={"payload": source.payload.model_copy(update={"authority_revision": REVISION})})

    host.transform = current
    reply = platform_read(request, ACTOR, host, now=lambda: NOW)
    assert isinstance(reply.result, EvaluationDisplay)
    assert reply.result.state == "incomplete"
    assert reply.result.measurements is None
    assert reply.result.receipt is None


def test_same_deadline_includes_authority_refresh() -> None:
    host = Host()
    times = iter((0.0, 0.1, 0.2, 2.0))
    reply = platform_read(host.example("research"), ACTOR, host, now=lambda: NOW, timer=lambda: next(times))
    redacted(reply, "deadline_exceeded")
    assert host.grants == [2.0, 2.0]
    assert host.reads == [2.0]


def test_unsupported_protocol_and_client_supplied_actor_are_rejected() -> None:
    registry = ContractRegistry((PlatformReadRequest, PlatformReadReply))
    request = Host().example("availability").to_wire()
    with pytest.raises(ContractError, match="unknown_schema"):
        registry.parse_value({**request, "contract": "gefi.model.platform-read-request.v2"})
    with pytest.raises(ContractError, match="unknown_field"):
        registry.parse_value({**request, "actor": ACTOR.to_wire()})
    denied = platform_read(Host().example("research"), None).to_wire()
    with pytest.raises(ContractError, match="withholds the subject"):
        registry.parse_value({**denied, "subject": request["subject"]})


def test_current_reviewed_row_does_not_enable_other_capabilities_or_survive_expiry() -> None:
    host = Host()
    host.mode = Integration.INTEGRATED
    at = NOW
    valid_until = "2026-03-02T18:00:00Z"

    def ready(source: PlatformSourceRead) -> PlatformSourceRead:
        assert isinstance(source.payload, CapabilityMatrix)
        assigned = tuple(
            row.model_copy(
                update={
                    "status": "ready_for_owner",
                    "blockers": (),
                    "scope": host.scope.identity,
                    "next": "owner_decision",
                    "evidence_class": EvidenceClass.REPRODUCED,
                    "receipt": digest("verified-fixture-receipt"),
                    "valid_until": valid_until,
                }
            )
            if row.capability == host.scope.capability
            else row
            for row in source.payload.rows
        )
        return source.model_copy(
            update={
                "payload": source.payload.model_copy(
                    update={
                        "authority_revision": REVISION,
                        "integration": Integration.INTEGRATED,
                        "rows": assigned,
                    }
                )
            }
        )

    host.transform = ready
    availability = platform_read(host.example("availability"), ACTOR, host, now=lambda: at)
    assert isinstance(availability.result, AvailabilityDisplay)
    assert [row.capability for row in availability.result.rows if row.status == "owner_review_required"] == [
        "structured_chart_reading"
    ]
    assert not availability.authorizes
    request = host.example("evaluation")
    evaluation = platform_read(request, ACTOR, host, now=lambda: at)
    assert isinstance(evaluation.result, EvaluationDisplay)
    assert evaluation.result.state == "reviewed"
    assert evaluation.result.receipt == digest("verified-fixture-receipt")
    at = valid_until
    expired = platform_read(request, ACTOR, host, now=lambda: at)
    assert isinstance(expired.result, EvaluationDisplay)
    assert expired.result.state == "incomplete"
    assert expired.result.receipt is None
    assert expired.result.measurements is None


def test_published_examples_match_fixture_output() -> None:
    cases = Path(__file__).resolve().parents[2] / "pilots/families/platform-read/examples.v1.json"
    registry = ContractRegistry((PlatformReadRequest, PlatformReadReply))
    for name, pair in strict_loads(cases.read_bytes()).items():
        request = registry.parse_value(pair["request"])
        assert isinstance(request, PlatformReadRequest)
        if name == "denied":
            reply = platform_read(request, None)
        else:
            reply = platform_read(request, ACTOR, Host(saved=name == "saved-chart"), now=lambda: NOW)
        assert registry.parse_value(pair["reply"]) == reply
