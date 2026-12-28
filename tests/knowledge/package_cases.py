"""An invented runway package, whole and with gaps (issue #174). All products, sources and claims are made up.

`uv run python tests/knowledge/package_cases.py` writes the file for sessions A, D and F.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parents[1]))

from knowledge.test_datasets import ALL, A, B, Desk, cell
from knowledge.test_library import NEED, TESTED, Product
from knowledge_support import DECISION, FAR, PAST, H, admit, claim, evidence, right, source

from gefi_model.contracts.common import Integration
from gefi_model.knowledge.assembly import SpecialistAssembly, assemble
from gefi_model.knowledge.datasets import Access
from gefi_model.knowledge.package import (
    PERMISSIONS,
    Compiler,
    Dependencies,
    Held,
    KnowledgePackage,
    ProjectGrant,
    SlotList,
    binding,
    public,
)

FILE = Path(__file__).parents[2] / "experiments/adaptation/package-cases.v1.json"
SLOTS = Path(__file__).parents[2] / "experiments/adaptation/gf-m38-slots.v1.json"
PURPOSE = "credit_review"
SOUND = Dependencies(closure="complete", evidence_sha256=H("comparison"))
TEMPLATE = {
    "area": "financial-model", "skill": "financial-model", "status": "rehearsal", "description": "Invented.",
    "words": [], "examples": [], "instruction": "Propose the calculation, or say what is missing.",
    "tools": {"propose_calculation": "required"}, "figures": "none", "output": "tool",
    "limits": {"max_output_tokens": 256, "max_total_tokens": 8000, "max_wall_ms": 60000, "max_attempts": 2,
               "latency_p95_us": None},
    "evaluations": ["independent-oracle"],
}  # fmt: skip


def grant(source_id: str = "guide", **over: Any) -> ProjectGrant:
    fields: dict[str, Any] = {
        "source_id": source_id, "revision": "r1", "tenants": ("tenant-a",), "purposes": (PURPOSE,),
        "permissions": PERMISSIONS, "not_before": PAST, "expires_at": FAR, "requested_by": "writer",
        "decided_by": "rights-officer", **over,
    }  # fmt: skip
    return ProjectGrant(**fields)


class Bench:
    """The slots of GF-M38 on an invented product: one project guide, and one table of tenant A."""

    def __init__(self, path: Any = ":memory:") -> None:
        self.desk = Desk(path)
        self.product = Product()
        body = {
            "units": {"money": "Minor units"}, "horizon": "12 months", "rounding": "half-even",
            "missingValues": "refused",
        }  # fmt: skip
        self.product.add("runway", {"body": body}, routed_versions=["runway-1_0_0"])
        for name in ("startup", "valuation"):
            self.product.add(name, {}, routed_versions=[f"{name}-1_0_0"])
        real = json.loads(SLOTS.read_bytes())
        numbers = {"GF-M31": "GF-T2", "GF-M32": "GF-T3"}
        for slot in real["slots"]:
            slot["models"] = [numbers[m] for m in slot["models"]]
        self.slots = SlotList.model_validate({**real, "model_id": "GF-T1"}, strict=False)
        research = self.desk.research
        research.register_source(source("guide"))
        for kind in ALL:
            research.decide_right(right(kind, "guide"))
        self.desk.deliver("ledger", cell("r1"))
        self.desk.deliver("foreign", cell("r9"), access=B, dataset="other")
        self.knowledge = []
        for slot in self.slots.slots:
            origin = "ledger" if slot.name == "cash_basis" else "guide"
            self.claim(f"about-{slot.name}", origin)
            self.knowledge.append((slot.name, f"about-{slot.name}"))
        self.grants = [grant()]
        self.compiler = self.reader()
        self.access = A

    def claim(self, name: str, origin: str, **over: Any) -> None:
        fields = {"kind": "accepted_decision", "proof": DECISION, "evidence": (evidence(origin),), **over}
        admit(self.desk.research, claim(name, **fields), verify=fields["kind"] != "research_proposal")

    def reader(self) -> Compiler:
        return Compiler(self.product.library(), self.desk.data, lambda: self.grants)

    def assembly(self, **over: Any) -> SpecialistAssembly:
        fields: dict[str, Any] = {
            "model": "GF-T1", "engine_version": "runway-1.0.0", "concepts": [s.name for s in self.slots.slots],
            "knowledge": self.knowledge, "datasets": (NEED,), "evaluations": (TESTED,),
            "tools": ("propose_calculation",), "author": "writer", "owner": "model-owner",
            "integration": Integration.MOCK, **over,
        }  # fmt: skip
        return assemble(self.compiler.library, self.desk.research, **fields)

    def package(
        self, assembly: SpecialistAssembly | None = None, access: Access | None = None, **over: Any
    ) -> KnowledgePackage:
        fields = {"dependencies": SOUND, **over}
        return self.compiler.package(assembly or self.assembly(), self.slots, access or self.access, PURPOSE, **fields)

    def held(self) -> Held:
        made = self.assembly()
        return Held(self.compiler, self.package(made), made, self.slots, self.access)


def render() -> str:
    whole = Bench()
    good = whole.package()
    gaps = Bench()
    gaps.knowledge = [k for k in gaps.knowledge if k[0] != "counterexamples"]
    made = gaps.assembly()
    gaps.desk.research.revoke("claim:about-units", actor="reviewer", reason="withdrawn")
    bad = gaps.package(made, dependencies=Dependencies(closure="incomplete", evidence_sha256=H("comparison")))
    body = {
        "fixture": "gefi.model.package-cases.v1",
        "integration": "mock",
        "note": "Invented records. Even the complete package is disabled and qualifies nothing.",
        "complete": {
            "summary": public(good),
            "package": good.model_dump(mode="json"),
            "binding": binding(good, TEMPLATE, name="runway-mock", version="0.1"),
        },
        "refused": {
            "summary": public(bad),
            "binding": binding(bad, TEMPLATE, name="runway-mock", version="0.1"),
        },
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    FILE.write_text(render(), encoding="utf-8")
