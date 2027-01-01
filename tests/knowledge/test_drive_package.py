"""Synthetic Drive documents crossing the existing independently reviewed package interface."""

from drive.test_parsers import para, word, word_row
from knowledge.package_cases import Bench, grant
from knowledge_support import GUARD, READ, H, refuses, right

from gefi_model.adapters.drive.index import DriveIndex, DriveScope
from gefi_model.adapters.drive.parsers import parse_isolated
from gefi_model.adapters.drive.source import DOCX, FOLDER, FileMeta, FixtureDrive
from gefi_model.contracts.common import Integration
from gefi_model.knowledge.package import public


def test_a_drive_quote_fills_a_runway_slot_without_granting_training_or_distribution() -> None:
    bench = Bench()
    research = bench.desk.research
    root, name, revision = "test-drive-root", "test-drive-guide", "v1"
    guide = word(
        "<w:tbl>"
        + word_row(para("Metric"), para("Calculation"), header=True)
        + word_row(para("Synthetic runway"), para("Opening cash divided by monthly cash outflow"))
        + "</w:tbl>"
    )
    drive = FixtureDrive(
        {
            root: FileMeta(root, "Synthetic", FOLDER, revision),
            name: FileMeta(name, "Synthetic example", DOCX, revision, parents=(root,)),
        },
        {name: guide},
    )
    scope = DriveScope("training-fixture", root, {root: "all"})
    with DriveIndex(
        ":memory:", research, guard=GUARD, actor="importer", parser=parse_isolated, clock=bench.desk.clock
    ) as index:
        index.sync(drive, scope)
        assert index.find("outflow") == []
        for kind in READ:
            research.decide_right(right(kind, name, revision))
        index.sync(drive, scope)
        [hit] = index.find("outflow")
        citation = index.claim_evidence(hit.chunk_id, stance="supports", integration=Integration.MOCK)
        index.confirm_claim_evidence(citation, integration=Integration.MOCK)
        assert (citation.source_id, citation.revision, citation.quote_sha256) == (
            name,
            revision,
            hit.source.reference.content_sha256,
        )
        refuses(
            "drive_citation_mismatch",
            index.confirm_claim_evidence,
            citation.model_copy(update={"quote_sha256": H("fabricated excerpt")}),
            integration=Integration.MOCK,
        )
        refuses(
            "drive_citation_integration_mismatch",
            index.confirm_claim_evidence,
            citation,
            integration=Integration.INTEGRATED,
        )

        bench.claim("drive-runway", name, evidence=(citation,))
        bench.knowledge = [
            (slot, claim if slot != "runway_definition" else "drive-runway") for slot, claim in bench.knowledge
        ]
        # A reviewed project grant still cannot create the underlying storage or use rights.
        bench.grants.append(grant(name, revision=revision))
        held = bench.held()
        assert held.problems("retrieval") == []
        assert "display_not_granted" in held.problems("display")
        assert "adaptation_not_granted" in held.problems("adaptation")
        assert held.package.integration is Integration.MOCK
        assert not held.package.qualified
        safe = str(public(held.package))
        assert all(value not in safe for value in (name, citation.quote_sha256, "Opening cash", "drive-runway"))

        del drive.files[name]
        index.sync(drive, scope)
        assert index.find("outflow") == []
        assert held.problems("retrieval") == ["package_changed"]
        refuses("citation_withdrawn", index.confirm_claim_evidence, citation, integration=Integration.MOCK)
