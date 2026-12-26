"""Ask the knowledge store about the same records. Reads JSON from stdin, writes its problems for each case.

Run by `provenance.test.ts` when KNOWLEDGE_PYTHON names an interpreter that has `gefi_model`.
"""

import json
import sys

from gefi_model.knowledge.contracts import RightsDecision, SourceRevision
from gefi_model.knowledge.policy import REQUIRES, AdmissionPolicy
from gefi_model.knowledge.research import ResearchStore

request = json.load(sys.stdin)
policy = AdmissionPolicy(
    "demo-gefi",
    "synthetic-1",
    producers=frozenset({"fixture-producer"}),
    verifiers=frozenset({"fixture-verifier"}),
    reviewers=frozenset({"fixture-reviewer"}),
    rights_officers=frozenset({"fixture-officer"}),
)
answers = []
for case in request["cases"]:
    store = ResearchStore(":memory:", policy, clock=lambda: request["now"])
    source = SourceRevision.model_validate_json(json.dumps(case["source"]))
    store.register_source(source)
    for item in case["rights"]:
        store.decide_right(RightsDecision.model_validate_json(json.dumps(item)))
    if case["revoked"]:
        store.revoke(f"source:{source.source_id}", actor="fixture-officer", reason="synthetic")
    answers.append(store.source_problems(source.source_id, source.revision, case["use"]))
json.dump(
    {"requires": {use: [str(right) for right in rights] for use, rights in REQUIRES.items()}, "answers": answers},
    sys.stdout,
)
