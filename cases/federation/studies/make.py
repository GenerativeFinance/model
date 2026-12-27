"""Writes the synthetic control: six invented participants of three institutions."""

import hashlib
import json
from pathlib import Path

from gefi_model.profiles.protocols.study import StudyAuthority, StudyEvidence, reference

KEY = b"synthetic key, for the example only"
STUDY, ROUND, POLICY = "study-1", "round-7", "cohort-policy-2"
MODEL = hashlib.sha256(b"synthetic model").hexdigest()


def documents(size: int = 6, institutions: int = 3) -> tuple[StudyAuthority, StudyEvidence]:
    """The last participant drops out. Everything else is as it should be."""
    names = [reference(KEY, STUDY, "participant", f"synthetic participant {n}") for n in range(size)]
    owners = [reference(KEY, STUDY, "institution", f"synthetic institution {n % institutions}") for n in range(size)]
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


if __name__ == "__main__":
    for file, document in zip(("authority.json", "evidence.json"), documents(), strict=True):
        Path(__file__).with_name(file).write_text(json.dumps(document.to_wire(), indent=2) + "\n", "utf-8")
