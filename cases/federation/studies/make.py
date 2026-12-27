"""Writes the synthetic control: six invented participants of three institutions.

Who makes the references and who makes the commitments hold different keys. The holder of the second one can then not
try names against the references.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

from gefi_model.contracts import Contract
from gefi_model.profiles.protocols.assess import rules, set_commitment
from gefi_model.profiles.protocols.eligibility import commitment
from gefi_model.profiles.protocols.exchange import ProtocolExchange
from gefi_model.profiles.protocols.study import StudyAuthority, StudyEvidence, reference
from gefi_model.profiles.protocols.terms import RoundRecord, StudyTerms

KEY = b"synthetic key, for the example only"
REFERENCE_KEY = b"synthetic key of the reference desk"
STUDY, ROUND, POLICY = "study-1", "round-7", "cohort-policy-2"
MODEL = hashlib.sha256(b"synthetic model").hexdigest()


def documents(size: int = 6, institutions: int = 3) -> tuple[StudyAuthority, StudyEvidence]:
    """The last participant drops out. Everything else is as it should be."""
    names = [reference(REFERENCE_KEY, STUDY, "participant", f"synthetic participant {n}") for n in range(size)]
    owners = [
        reference(REFERENCE_KEY, STUDY, "institution", f"synthetic institution {n % institutions}") for n in range(size)
    ]
    window = {"not_before": "2026-12-20T00:00:00Z", "expires_at": "2027-01-20T00:00:00Z"}
    authority = {
        "contract": StudyAuthority.CONTRACT,
        "origin": "synthetic",
        "as_of": "2026-12-26T09:00:00Z",
        "expires_at": "2026-12-26T21:00:00Z",
        "study": {
            "study_id": STUDY,
            "purpose": "cash-forecast-research",
            "data_scopes": ["synthetic-cash-flows"],
            "data_class": "synthetic",
            "mode": "simulation",
            "model_version_hash": MODEL,
            "protocol_version": "1",
            "approval": {"approval_id": "study-approval-1", "expires_at": "2027-01-01T00:00:00Z"},
        },
        "policy": {
            "policy_id": POLICY,
            "eligible_categories": ["treasury"],
            "minimum_participants": 5,
            "minimum_contributors": 4,
            "minimum_institutions": 3,
            "maximum_institution_percent": 40,
        },
        "privacy_budget": {
            "protected_scope": "scope-a",
            "adjacency": "add_or_remove_one",
            "delta": "0.00001",
            "epsilon": "3",
            "exposures_before": 1,
        },
        "participants": {
            "revision": 4,
            "members": [
                {"participant": name, "institution": owner, "category": "treasury"}
                for name, owner in zip(names, owners, strict=True)
            ],
        },
        "consents": [
            {
                "consent_id": f"consent-{n}",
                "participant": name,
                "institution": owner,
                "study_id": STUDY,
                "purpose": "cash-forecast-research",
                "data_scopes": ["synthetic-cash-flows"],
                "policy_id": POLICY,
                "set_revision": 4,
                **window,
                "attestation": hashlib.sha256(f"synthetic record {n}".encode()).hexdigest(),
            }
            for n, (name, owner) in enumerate(zip(names, owners, strict=True))
        ],
        "withdrawals": [],
        "rounds": [
            {
                "round_id": ROUND,
                "study_id": STUDY,
                "set_revision": 4,
                "policy_id": POLICY,
                "model_version_hash": MODEL,
                "opened_at": "2026-12-26T08:00:00Z",
                "closed_at": "2026-12-26T08:30:00Z",
            }
        ],
    }
    evidence = {
        "contract": StudyEvidence.CONTRACT,
        "origin": "synthetic",
        "study_id": STUDY,
        "round_id": ROUND,
        "set_revision": 4,
        "policy_id": POLICY,
        "model_version_hash": MODEL,
        "aggregation": {
            "backend": "public-simulation",
            "mode": "simulation",
            "stated_minimum": 4,
            "verification": "unavailable",
        },
        "contributions": [
            {
                "participant": name,
                "institution": owner,
                "round_id": ROUND,
                "set_revision": 4,
                "model_version_hash": MODEL,
                "protocol_version": "1",
            }
            for name, owner in zip(names[:-1], owners[:-1], strict=True)
        ],
        "dropped": names[-1:],
        "accounting": {
            "study_id": STUDY,
            "round_id": ROUND,
            "set_revision": 4,
            "protected_scope": "scope-a",
            "adjacency": "add_or_remove_one",
            "delta": "0.00001",
            "epsilon": "2.658553612289",
            "exposures": [
                {"exposure_id": "release-1", "round_id": "round-6", "noise_multiplier": "2"},
                {"exposure_id": "release-2", "round_id": ROUND, "noise_multiplier": "3"},
            ],
        },
        "claims": ["simulation_ran"],
    }
    return (
        StudyAuthority.model_validate_json(json.dumps(authority)),
        StudyEvidence.model_validate_json(json.dumps(evidence)),
    )


Json = dict[str, Any]
BACKEND = "public-simulation"
VERSION: str = rules()["backends"][BACKEND]["versions"][0]
CAPTURED = Path(__file__).parents[1] / "captured" / "fl-round-simulation.json"


def exchange(cohort: int) -> ProtocolExchange:
    """The captured answer of the simulation, with another cohort. So it is synthetic."""
    wire = json.loads(CAPTURED.read_text("utf-8"))
    asked, said = json.loads(wire["request"]), json.loads(wire["response"])
    asked["num_clients"] = said["num_clients"] = cohort
    said["update_commitments"] = [hashlib.sha256(f"update {n}".encode()).hexdigest() for n in range(cohort)]
    wire |= {"exchange_id": f"synthetic-round-{cohort}", "origin": "synthetic"}
    wire |= {"request": json.dumps(asked), "response": json.dumps(said)}
    return ProtocolExchange.model_validate_json(json.dumps(wire))


def terms_for(authority: StudyAuthority) -> Json:
    """What the authority writes beside this record. Its rounds follow each other in the order of the record."""
    window = {"not_before": "2026-12-01T00:00:00Z", "expires_at": "2027-02-01T00:00:00Z"}
    backend = {"backend": BACKEND, "version": VERSION}
    named = [item.round_id for item in authority.rounds]
    return {
        "contract": StudyTerms.CONTRACT,
        "origin": "synthetic",
        "study_id": authority.study.study_id,
        "authority_commitment": commitment(KEY, "authority", authority.to_wire()),
        "consent_text_version": "text-3",
        "retention_days": 30,
        "backends": [dict(backend)],
        "institutions": [
            {
                "policy_id": f"institution-policy-{n}",
                "institution": owner,
                "purposes": ["cash-forecast-research"],
                "data_scopes": ["synthetic-cash-flows"],
                "backends": [dict(backend)],
                "minimum_contributors": 4,
                "minimum_institutions": 3,
                "epsilon": "3",
                "delta": "0.00001",
                "maximum_retention_days": 90,
                **window,
                "attestation": hashlib.sha256(f"synthetic policy {n}".encode()).hexdigest(),
            }
            for n, owner in enumerate(dict.fromkeys(item.institution for item in authority.participants.members))
        ],
        "consents": [
            {"consent_id": item.consent_id, "text_version": "text-3", "record_version": 1}
            for item in authority.consents
        ],
        "rounds": [
            {
                "round_id": name,
                "number": n + 1,
                "previous_round": named[n - 1] if n else None,
                "set_commitment": set_commitment(authority, KEY),
                "abandoned": False,
            }
            for n, name in enumerate(named)
        ],
    }


def record_for(evidence: StudyEvidence, terms: Json, previous: str | None = None, run: int | None = None) -> Json:
    """What the coordinator writes beside the evidence. `previous` comes from the decision before."""
    unplanned = {"number": 1, "set_commitment": "0" * 64}
    plan = next((item for item in terms["rounds"] if item["round_id"] == evidence.round_id), unplanned)
    cohort = len(evidence.contributions)
    return {
        "contract": RoundRecord.CONTRACT,
        "origin": "synthetic",
        "study_id": evidence.study_id,
        "round_id": evidence.round_id,
        "number": plan["number"],
        "evidence_digest": evidence.digest(),
        "previous_evidence": previous,
        "aggregation": {
            "backend": BACKEND,
            "version": VERSION,
            "round_id": evidence.round_id,
            "set_commitment": plan["set_commitment"],
            "contributors": cohort,
            "exchange": exchange(cohort if run is None else run).digest(),
        },
    }


def companions(
    authority: StudyAuthority, evidence: StudyEvidence, cohort: int | None = None
) -> tuple[StudyTerms, RoundRecord, ProtocolExchange]:
    terms = terms_for(authority)
    return (
        StudyTerms.model_validate_json(json.dumps(terms)),
        RoundRecord.model_validate_json(json.dumps(record_for(evidence, terms, run=cohort))),
        exchange(len(evidence.contributions) if cohort is None else cohort),
    )


FILES = ("authority.json", "evidence.json", "terms.json", "record.json", "exchange.json")


def everything() -> tuple[Contract, ...]:
    first = documents()
    return (*first, *companions(*first))


if __name__ == "__main__":
    for file, document in zip(FILES, everything(), strict=True):
        Path(__file__).with_name(file).write_text(json.dumps(document.to_wire(), indent=2) + "\n", "utf-8")
