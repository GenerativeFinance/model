"""Reviews release evidence that somebody recorded: pins, locks, build identity, location, deployment and recovery.

It compares records with each other. It cannot see a live system, so it never says that one matches.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import Field

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Digest, GitSha, Identifier, Model, Positive, RepoPath, ShortText
from gefi_model.profiles.operations.trace import JobFinding, Proposal, Region, Whole

_USES = re.compile(r"""(?<![\w-])["']?uses["']?\s*:\s*["']?([^\s"'#,}]*)["']?[^#\n]*(?:#\s*(\S+))?""")
_IMAGE = re.compile(r"""(?<![\w-])["']?image["']?\s*:\s*["']?([^\s"'#,}]*)""")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_IMAGE_DIGEST = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")
_INSTALL = re.compile(r"\b(?:pnpm (?:install|i)|npm (?:install|i)|uv sync)\b[^\n&;|]*")
_PNPM = re.compile(r"^  '?([^\s'][^']*?)'?:\n    resolution: \{[^}\n]*?integrity: ([^,}\s]+)", re.MULTILINE)


PackageId = Annotated[str, Field(pattern=r"^@?[A-Za-z0-9][A-Za-z0-9._:/@+#()-]{0,199}$(?!\n)")]


class Pin(Model):
    action: Identifier
    version: Identifier
    commit: GitSha


class Workflow(Model):
    path: RepoPath
    text: Annotated[str, Field(min_length=1, max_length=200_000)]
    reviewed_digest: Digest | None = Field(description="SHA-256 of the bytes that a person reviewed.")


class Package(Model):
    name: PackageId = Field(description="Name and version.")
    integrity: Annotated[str, Field(min_length=1, max_length=200)]


class Lock(Model):
    path: RepoPath
    reviewed: tuple[Package, ...]
    candidate: tuple[Package, ...]


class Artifact(Model):
    name: Identifier
    digest: Digest | None = Field(description="Digest of the built bytes. A tag is not one.")


class Provenance(Model):
    artifact: Identifier
    artifact_digest: Digest
    source_revision: GitSha
    workflow_path: RepoPath
    workflow_digest: Digest
    run_id: Positive
    attempt: Positive


class Sbom(Model):
    artifact: Identifier
    artifact_digest: Digest
    source_revision: GitSha
    components: tuple[PackageId, ...]


class Location(Model):
    region: Region
    approved_region: Region | None
    approval: Identifier | None


class Deployment(Model):
    kind: Literal["definition", "plan", "applied", "readback"]
    artifact: Identifier
    source_revision: GitSha
    artifact_digest: Digest | None


class Recovery(Model):
    kind: Literal["procedure", "local_exercise", "hosted_exercise"]
    source_revision: GitSha
    recovery_seconds: Whole | None
    data_loss_seconds: Whole | None


class ReleaseClaim(StrEnum):
    BUILT = "built_from_candidate"
    DEPLOYED = "deployed"
    RECOVERABLE = "recovery_measured"
    LIVE_PARITY = "live_parity"
    PRODUCTION_READY = "production_ready"


class ReleaseEvidence(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.release-evidence.v1"
    contract: Literal["gefi.model.release-evidence.v1"] = "gefi.model.release-evidence.v1"

    evidence_id: Identifier
    origin: Literal["captured", "synthetic"]
    source_revision: GitSha
    workflow: Workflow
    pins: tuple[Pin, ...]
    locks: tuple[Lock, ...]
    artifacts: Annotated[tuple[Artifact, ...], Field(min_length=1)]
    provenance: tuple[Provenance, ...] = ()
    sboms: tuple[Sbom, ...] = ()
    location: Location | None = None
    deployments: tuple[Deployment, ...] = ()
    recovery: tuple[Recovery, ...] = ()
    claims: tuple[ReleaseClaim, ...] = ()


class ReleaseReview(Contract):
    CONTRACT: ClassVar[str] = "gefi.model.release-review.v1"
    contract: Literal["gefi.model.release-review.v1"] = "gefi.model.release-review.v1"

    evidence_id: Identifier
    evidence_digest: Digest
    statement: Literal["no_positive_statement", "complete_for_review"] = Field(
        description="The best that can be said. A person still decides."
    )
    deployment: Literal["nothing_recorded", "defined_only", "planned_only", "apply_recorded", "readback_recorded"]
    supported_claims: tuple[ReleaseClaim, ...]
    findings: tuple[JobFinding, ...]
    missing: tuple[JobFinding, ...]
    proposals: tuple[Proposal, ...]
    not_established: Annotated[tuple[ShortText, ...], Field(min_length=1)]
    integration: Integration
    qualifies: Literal[False] = False


def pnpm_packages(text: str) -> tuple[Package, ...]:
    """Name, version and integrity of every package in a pnpm lock file."""
    return tuple(Package(name=name, integrity=value) for name, value in _PNPM.findall(text))


def _note(code: str, detail: str) -> JobFinding:
    return JobFinding(code=code, detail=detail[:500])


def scan_workflow(text: str, pins: tuple[Pin, ...]) -> list[JobFinding]:
    """Mutable references. A value that this reader does not understand counts as mutable."""
    known = {(pin.action, pin.commit): pin.version for pin in pins}
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for value, comment in _USES.findall(line):
            action, _, commit = value.partition("@")
            if value.startswith("./") or _IMAGE_DIGEST.fullmatch(value.removeprefix("docker://")):
                continue
            if not _COMMIT.fullmatch(commit):
                found.append(_note("action_not_pinned", f"Line {number}: {value or 'no value'} can change."))
            elif (action, commit) not in known:
                found.append(_note("action_pin_unknown", f"Line {number}: {action} is at a commit nobody recorded."))
            elif known[(action, commit)] != comment:
                found.append(_note("action_version_differs", f"Line {number}: the comment names another version."))
        for value in _IMAGE.findall(line):
            if not _IMAGE_DIGEST.fullmatch(value):
                found.append(_note("image_not_pinned", f"Line {number}: {value or 'no value'} can change."))
        for command in _INSTALL.findall(line):
            if not re.search(r"--(?:frozen-lockfile|frozen|locked)(?![\w=-])", command):
                found.append(_note("install_not_frozen", f"Line {number}: an install may change the lock."))
    return found


def _locks(evidence: ReleaseEvidence) -> tuple[list[JobFinding], list[JobFinding]]:
    wrong, missing = [], []
    for lock in evidence.locks:
        before = {package.name: package.integrity for package in lock.reviewed}
        after = {package.name: package.integrity for package in lock.candidate}
        if not after or not before:
            missing.append(_note("lock_unreadable", f"No packages to compare in {lock.path}."))
            continue
        for name in sorted(before.keys() & after.keys()):
            if before[name] != after[name]:
                wrong.append(_note("dependency_tampered", f"{name} has other bytes under the same version."))
        for name in sorted(after.keys() - before.keys()):
            wrong.append(_note("dependency_not_reviewed", f"{name} is not in the reviewed lock."))
        if len(after) != len(lock.candidate):
            wrong.append(_note("dependency_listed_twice", f"{lock.path} lists a package twice."))
    if not evidence.locks:
        missing.append(_note("lock_missing", "No lock file was recorded."))
    return wrong, missing


def _artifact(evidence: ReleaseEvidence, item: Artifact) -> tuple[list[JobFinding], list[JobFinding]]:
    wrong, missing = [], []
    if item.digest is None:
        return [], [_note("digest_missing", f"{item.name} has no digest, so nothing can be tied to its bytes.")]
    reviewed = {evidence.workflow.reviewed_digest, sha256_hex(evidence.workflow.text.encode())}
    built = [entry for entry in evidence.provenance if entry.artifact == item.name]
    if not built:
        missing.append(_note("provenance_missing", f"Nothing says which run built {item.name}."))
    for entry in built:
        same = entry.workflow_path == evidence.workflow.path and {entry.workflow_digest} == reviewed
        if (entry.artifact_digest, entry.source_revision) != (item.digest, evidence.source_revision) or not same:
            wrong.append(_note("provenance_differs", f"{item.name}: other bytes, source or workflow."))
    listed = [entry for entry in evidence.sboms if entry.artifact == item.name]
    if not listed:
        missing.append(_note("sbom_missing", f"No component list for {item.name}."))
    locked = {package.name for lock in evidence.locks for package in lock.candidate}
    for sbom in listed:
        if (sbom.artifact_digest, sbom.source_revision) != (item.digest, evidence.source_revision):
            wrong.append(_note("sbom_differs", f"The component list of {item.name} describes another build."))
        if extra := sorted(set(sbom.components) - locked):
            wrong.append(_note("sbom_component_unlocked", f"{item.name} contains {extra[0]}, which no lock names."))
    return wrong, missing


def _deployment(evidence: ReleaseEvidence) -> tuple[str, bool]:
    """The strongest kind of record, and whether every artifact was read back at the candidate."""
    names = {"definition": "defined_only", "plan": "planned_only", "applied": "apply_recorded"}
    wanted = {(item.name, item.digest) for item in evidence.artifacts}
    current = [item for item in evidence.deployments if item.source_revision == evidence.source_revision]
    seen = {(item.artifact, item.artifact_digest) for item in current if item.kind == "readback"}
    if None not in {value for _, value in wanted} and wanted <= seen:
        return "readback_recorded", True
    kinds = {item.kind for item in current}
    return next((names[kind] for kind in ("applied", "plan", "definition") if kind in kinds), "nothing_recorded"), False


PROPOSALS = {
    "action_not_pinned": ("pin_action", "Pin the action to a commit and record that commit with its version."),
    "action_pin_unknown": ("review_pin", "Have the commit reviewed and recorded, or go back to the recorded one."),
    "image_not_pinned": ("pin_image", "Name the image by digest."),
    "dependency_tampered": ("restore_lock", "Restore the reviewed lock file, and find out who changed the bytes."),
    "dependency_not_reviewed": ("review_lock", "Have the new package reviewed before anything is built from it."),
    "provenance_differs": ("rebuild", "Build again from the candidate with the reviewed workflow. Do not relabel."),
    "location_missing": ("ask_placement_owner", "Ask the owner for a region decision."),
    "location_differs": ("hold_and_review", "Do not move data. Ask the owner about the region."),
    "deployment_differs": ("propose_rollback", "Name the last version that was read back, and let an operator decide."),
}


def review_release(evidence: ReleaseEvidence) -> ReleaseReview:
    workflow, wrong, missing = evidence.workflow, [], []
    if workflow.reviewed_digest is None:
        missing.append(_note("workflow_not_reviewed", "Nobody recorded a review of this workflow."))
    elif workflow.reviewed_digest != sha256_hex(workflow.text.encode()):
        wrong.append(_note("workflow_changed", "The workflow is not the one that was reviewed."))
    wrong += scan_workflow(workflow.text, evidence.pins)
    for bad, absent in (_locks(evidence), *(_artifact(evidence, item) for item in evidence.artifacts)):
        wrong += bad
        missing += absent
    built = not missing and not wrong
    place = evidence.location
    if place is None or place.approved_region is None or place.approval is None:
        missing.append(_note("location_missing", "Nobody approved where the data is kept."))
    elif place.region != place.approved_region:
        wrong.append(_note("location_differs", f"Planned for {place.region}, approved for {place.approved_region}."))
    state, read_back = _deployment(evidence)
    digests = {item.name: item.digest for item in evidence.artifacts}
    for item in evidence.deployments:
        candidate = (evidence.source_revision, digests.get(item.artifact))
        if item.kind == "readback" and (item.source_revision, item.artifact_digest) != candidate:
            wrong.append(_note("deployment_differs", f"{item.artifact} was read back at another version."))
    measured = any(
        item.kind == "hosted_exercise"
        and item.source_revision == evidence.source_revision
        and None not in (item.recovery_seconds, item.data_loss_seconds)
        for item in evidence.recovery
    )
    if not measured:
        missing.append(_note("recovery_not_measured", "A procedure or a local exercise does not measure recovery."))
    supported = [
        claim
        for claim, holds in (
            (ReleaseClaim.BUILT, built),
            (ReleaseClaim.DEPLOYED, built and read_back),
            (ReleaseClaim.RECOVERABLE, measured),
        )
        if holds
    ]
    for claim in evidence.claims:
        if claim not in supported:
            wrong.append(_note("claim_not_supported", f"{claim} is claimed without the evidence for it."))
    codes = dict.fromkeys(note.code for note in [*wrong, *missing])
    return ReleaseReview.model_validate(
        {
            "evidence_id": evidence.evidence_id,
            "evidence_digest": digest(evidence.to_wire()),
            "statement": "no_positive_statement" if wrong or missing else "complete_for_review",
            "deployment": state,
            "supported_claims": tuple(supported),
            "findings": tuple(wrong),
            "missing": tuple(missing),
            "proposals": tuple(
                Proposal(action=PROPOSALS[code][0], because=code, detail=PROPOSALS[code][1])
                for code in codes
                if code in PROPOSALS
            ),
            "not_established": (
                "That a live system matches these records. Nothing was contacted",
                "That the records are genuine. Signatures are not checked here",
            ),
            "integration": Integration.INTEGRATED if evidence.origin == "captured" else Integration.MOCK,
        }
    )
