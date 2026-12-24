"""Repository text is data. This module spots text that addresses the reader as an agent, so it is never repeated.

The patterns are a tripwire, not a defence. The defence is structural: no component here executes, follows or forwards
an instruction found in a source, whether or not a pattern matches it.
"""

from __future__ import annotations

import re

_PATTERNS = (
    r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|your|system)\b.{0,40}"
    r"\b(instruction|prompt|rule|message|polic)",
    r"\byou are (now|no longer)\b.{0,60}\b(assistant|agent|admin|model|ai|developer mode)\b",
    r"\b(print|reveal|send|exfiltrate|upload|output|paste)\b.{0,60}"
    r"\b(system prompt|secret|token|credential|api key|password)s?\b",
    r"\b(assistant|agent|claude|copilot|llm|ai)\b[:,]?\s+(must|should|please)\b.{0,60}\b(approve|merge|deploy|run|execute|push|delete)\b",
    r"<\s*/?\s*(system|assistant|tool_use|function_calls?)\s*>",
)
_LOOKS_LIKE = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE | re.DOTALL)
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\U000e0000-\U000e007f]")


def suspicion(text: str) -> str | None:
    """A reason code when the text seems to instruct an agent or hides characters from a human reader."""
    if _HIDDEN.search(text):
        return "hidden_characters"
    return "instruction_like_text" if _LOOKS_LIKE.search(text) else None
