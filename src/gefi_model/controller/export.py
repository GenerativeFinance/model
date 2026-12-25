"""Write a review packet to a local directory for a person to read."""

from __future__ import annotations

import json
from pathlib import Path

from gefi_model.controller.documents import ReviewPacket
from gefi_model.errors import GefiModelError, ReasonCode


def _line(text: str) -> str:
    """Untrusted text on one line, unable to form Markdown or HTML structure."""
    flat = " ".join(text.split())
    return "".join(f"\\{c}" if c in "\\`*_{}[]<>()#+!|~&" else c for c in flat)


def summary(packet: ReviewPacket) -> str:
    proposal, task = packet.proposal, packet.task
    candidate = proposal.candidate
    mock = packet.integration == "mock"
    lines = [
        f"# Review packet: {_line(task.title)}",
        "",
        "**MOCK RUN. This proves the workflow, not the patch.**" if mock else "Real components took part.",
        "",
        "Accepting records your decision. It does not push, merge or deploy anything.",
        "",
        "| Item | Value |",
        "|---|---|",
        f"| Packet digest | `{packet.digest()}` |",
        f"| Repository and base | {_line(candidate.repo)} at `{candidate.base_sha}` |",
        f"| Patch digest | `{candidate.patch_digest}` |",
        f"| Attempt | {proposal.attempt} |",
        f"| Written by | {_line(proposal.proposer.id)} |",
        f"| Replayed by | {_line(packet.review.reviewer.id)} |",
        f"| Model | {_line(proposal.model.model_id) if proposal.model else 'none'} |",
        f"| Expires | {packet.expires_at} |",
        "",
        "## Changed files",
        "",
        *[f"- {_line(path)}" for path in proposal.changed_paths],
        "",
        "## Tests",
        "",
        "| Test | Writer's run | Independent replay |",
        "|---|---|---|",
    ]
    first = {t.test_id: t.outcome for t in packet.execution.tests}
    second = {t.test_id: t.outcome for t in packet.replay.tests}
    lines += [
        f"| {_line(t)} | {first.get(t, 'not reported')} | {second.get(t, 'not reported')} |"
        for t in sorted({*first, *second, *packet.test_manifest.test_ids})
    ]
    lines += ["", "## Acceptance criteria", ""]
    lines += [f"- ({c.check}) {_line(c.statement)}" for c in task.acceptance]
    lines += ["", "## Not proven", ""]
    lines += [f"- {_line(b.message)}" for b in packet.qualification_blockers]
    lines += [f"- {_line(u)}" for u in packet.plan.unknowns]
    if packet.failed_attempts:
        lines += ["", "## Earlier attempts", ""]
        lines += [f"- {f.code}: {_line(f.message)}" for f in packet.failed_attempts]
    lines += ["", "## Rollback", "", _line(packet.plan.rollback), ""]
    return "\n".join(lines)


def export_packet(packet: ReviewPacket, patch: bytes, directory: Path) -> list[Path]:
    """Create three files in a new directory. Never overwrites."""
    try:
        directory.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        raise GefiModelError(ReasonCode.CONFLICT, "the output directory already exists") from None
    files = {
        "packet.json": json.dumps(packet.to_wire(), indent=2, sort_keys=True, ensure_ascii=False).encode() + b"\n",
        "candidate.patch": patch,
        "summary.md": summary(packet).encode(),
    }
    for name, body in files.items():
        (directory / name).write_bytes(body)
    return [directory / name for name in files]
