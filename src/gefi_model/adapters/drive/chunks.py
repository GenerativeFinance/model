"""Citable pieces of a document, and warning signs in their text."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from gefi_model.adapters.drive.parsers import Block
from gefi_model.canonical import digest, sha256_hex
from gefi_model.knowledge.holdout import visible

CHUNKER = "chunks-2"  # Change this when the output for the same document changes.
MAX_CHARS = 1_600

# Text that nobody sees, such as zero-width characters, direction overrides and tag characters.
_HIDDEN = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")
_INSTRUCTION = re.compile(
    r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|system|all)\b.{0,40}"
    r"\b(instructions?|prompts?|rules?|messages?)\b"
    r"|\byou are now\b|\b(reveal|print|repeat)\b.{0,30}\b(system prompt|credentials?|secrets?|api keys?)\b"
    r"|</?(system|assistant|tool_call|function_calls)\b|\[/?INST\]|<\|im_(start|end)\|>"
    r"|\b(run|execute)\b.{0,20}\b(the following|this) (command|script|code)\b",
    re.IGNORECASE | re.DOTALL,
)
QUARANTINE = frozenset({"instruction_like", "hidden_text"})


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    kind: str
    value: str
    heading: str
    text: str
    sha256: str
    flags: tuple[str, ...]

    @property
    def quarantined(self) -> bool:
        return not QUARANTINE.isdisjoint(self.flags)

    @property
    def section(self) -> str:
        """Where this is, short enough for a citation."""
        where = f"{self.kind} {self.value}"
        return (f"{self.heading[:300]}, {where}" if self.heading and self.kind != "range" else where)[:500]


def warnings(text: str) -> tuple[str, ...]:
    """Signs that a reviewer should look first. These patterns are a filter, not the protection.

    The protection is that document text is only ever returned as cited data.
    """
    found = []
    if _HIDDEN.search(text):
        found.append("hidden_text")
    if _INSTRUCTION.search(visible(text)):
        found.append("instruction_like")
    return tuple(found)


def _span(first: Block, last: Block) -> str:
    """`5-5` and `7-9` give `5-9`; `2` and `4` give `2-4`; ranges in one sheet give `S!A2:B2..S!A9:B9`."""
    if first is last:
        return first.value
    if first.kind == "range":
        return f"{first.value}..{last.value}"
    return f"{first.value.split('-')[0]}-{last.value.split('-')[-1]}"


def _make(file_id: str, revision: str, blocks: list[Block], suffix: str = "") -> Chunk:
    first, last = blocks[0], blocks[-1]
    value = _span(first, last) + suffix
    text = "\n\n".join(block.text for block in blocks)
    content = sha256_hex(text.encode())
    flags = dict.fromkeys([flag for block in blocks for flag in block.flags] + list(warnings(text)))
    identity = digest([CHUNKER, file_id, revision, first.kind, value, content])
    # A heading is repeated in the citation of what follows it, so a suspect one is not repeated.
    suspect = "instruction_like" in warnings(first.heading.replace("-", " "))
    return Chunk(identity, first.kind, value, "section" if suspect else first.heading, text, content, tuple(flags))


def chunk(file_id: str, revision: str, blocks: Iterable[Block]) -> list[Chunk]:
    """Join neighbours under one heading up to a size. A block with a warning flag stays on its own."""
    out: list[Chunk] = []
    group: list[Block] = []

    def flush() -> None:
        if group:
            out.append(_make(file_id, revision, group))
            group.clear()

    for block in blocks:
        flags = tuple(dict.fromkeys((*block.flags, *warnings(block.text))))
        alone = bool(flags)
        if len(block.text) > MAX_CHARS:
            flush()
            for start in range(0, len(block.text), MAX_CHARS):
                # Every part carries the warnings of the whole block, so a cut cannot hide one.
                part = Block(block.kind, block.value, block.text[start : start + MAX_CHARS], block.heading, flags)
                out.append(_make(file_id, revision, [part], f"@{start}-{start + len(part.text)}"))
            continue
        full = sum(len(item.text) + 2 for item in group) + len(block.text) > MAX_CHARS
        if group and (alone or full or group[0].heading != block.heading):
            flush()
        group.append(block)
        if alone:
            flush()
    flush()
    return out
