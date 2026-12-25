"""A small lexical reader for TypeScript: comments, strings, functions, route handlers and line numbers.

It is not a parser. It is enough to locate handlers and helper functions without a Node dependency, and the rules
that use it say so through their confidence.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from functools import cached_property

_REGEX_BEFORE = set("(,=:[!&|?{};+\n")
_ROUTE = re.compile(r"\b\w+\.(get|post|put|patch|delete)\s*\(\s*([\"'`])(/[^\"'`]*)\2\s*,")
_FUNCTION = re.compile(
    r"\bfunction\s*\*?\s*(\w+)\s*(?:<[^>(]*>)?\s*\("
    r"|\b(?:const|let)\s+(\w+)\s*(?::[^=\n]+)?=\s*(?:async\s*)?(?:<[^>(]*>\s*)?(?=\()"
)
_METHOD = re.compile(
    r"(?m)^[ \t]+(?:(?:public|private|protected|static|override)\s+)*(?:async\s+)?\*?#?"
    r"(?!(?:if|for|while|switch|catch|with|function|return|await|new|constructor|super)\b)(\w+)\s*(?=\()"
)
_ARROW = re.compile(r"\s*(?::\s*[^={]+?)?\s*=>\s*")
_PAIRS = {"(": ")", "[": "]", "{": "}"}


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def mask(text: str) -> tuple[str, str]:
    """Return the text without comments, and again without string contents. Offsets do not move.

    Template expressions stay visible in both, because they contain code.
    """
    code, bare = list(text), list(text)
    index, size = 0, len(text)
    templates: list[int] = []  # brace depth of each open `${`
    depth = 0
    previous = "\n"

    def hide(target: list[str], start: int, end: int) -> None:
        for position in range(start, min(end, size)):
            if target[position] != "\n":
                target[position] = " "

    def template(start: int) -> int:
        """Hide template text from `start`, stopping after the closing backtick or an opening `${`."""
        nonlocal depth
        position = start
        while position < size:
            if text[position] == "\\":
                position += 2
                continue
            if text[position] == "`":
                hide(bare, start, position)
                return position + 1
            if text.startswith("${", position):
                hide(bare, start, position)
                templates.append(depth)
                depth += 1
                return position + 2
            position += 1
        hide(bare, start, size)
        return size

    while index < size:
        char = text[index]
        if text.startswith("//", index):
            end = text.find("\n", index)
            end = size if end < 0 else end
            hide(code, index, end)
            hide(bare, index, end)
            index = end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = size if end < 0 else end + 2
            hide(code, index, end)
            hide(bare, index, end)
            index = end
            continue
        if char in "\"'" or (char == "/" and previous in _REGEX_BEFORE):
            end, in_class = index + 1, False
            while end < size and text[end] != "\n":
                if text[end] == "\\":
                    end += 1
                elif char == "/" and text[end] in "[]":
                    in_class = text[end] == "["
                elif text[end] == char and not in_class:
                    break
                end += 1
            hide(bare, index + 1, end)
            index, previous = end + 1, '"'
            continue
        if char == "`":
            index, previous = template(index + 1), '"'
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if templates and templates[-1] == depth:
                templates.pop()
                index, previous = template(index + 1), '"'
                continue
        if not char.isspace() or char == "\n":
            previous = char if char != "\n" or previous in _REGEX_BEFORE else previous
        index += 1
    return "".join(code), "".join(bare)


def closing(bare: str, start: int) -> int:
    """Offset just after the bracket that closes the one at `start`, or the end of the text."""
    stack: list[str] = []
    for index in range(start, len(bare)):
        char = bare[index]
        if char in _PAIRS:
            stack.append(_PAIRS[char])
        elif stack and char == stack[-1]:
            stack.pop()
            if not stack:
                return index + 1
    return len(bare)


@dataclass(frozen=True)
class Unit:
    """A function or a route handler: a span of one file."""

    file: SourceFile
    name: str
    start: int
    end: int
    method: str | None = None
    route: str | None = None

    @property
    def code(self) -> str:
        return self.file.code[self.start : self.end]

    @property
    def bare(self) -> str:
        return self.file.bare[self.start : self.end]


@dataclass(frozen=True)
class SourceFile:
    path: str
    text: str

    @cached_property
    def _masked(self) -> tuple[str, str]:
        return mask(self.text)

    @property
    def code(self) -> str:
        return self._masked[0]

    @property
    def bare(self) -> str:
        return self._masked[1]

    @cached_property
    def _line_starts(self) -> list[int]:
        return [0, *(match.end() for match in re.finditer("\n", self.text))]

    def line(self, offset: int) -> int:
        return bisect.bisect_right(self._line_starts, offset)

    def lines(self, start: int, end: int) -> str:
        """Lines `start` to `end`, inclusive and counted from 1."""
        return "\n".join(self.text.split("\n")[start - 1 : end])

    @property
    def line_count(self) -> int:
        return len(self._line_starts)

    @property
    def is_test(self) -> bool:
        return bool(re.search(r"\.(test|spec|integration)\.[cm]?[jt]sx?$|/tests?/|/fixtures?/", self.path))

    @cached_property
    def routes(self) -> tuple[Unit, ...]:
        found = []
        for match in _ROUTE.finditer(self.code):
            start = match.start()
            end = closing(self.bare, self.bare.index("(", start))
            # `http.post("/x", body)` is not a route. A handler has a function body or names a function in this file.
            inline = "=>" in self.bare[start:end] or "function" in self.bare[start:end]
            named = re.search(r",\s*(\w+)\s*(?:\([^()]*\)\s*)?\)$", self.bare[start:end])
            if inline or (named and any(f.name == named[1] for f in self.functions)):
                found.append(Unit(self, f"{match[1].upper()} {match[3]}", start, end, match[1].upper(), match[3]))
        return tuple(found)

    @cached_property
    def functions(self) -> tuple[Unit, ...]:
        found = []
        for match in _FUNCTION.finditer(self.bare):
            opening = match.end() - 1 if match[1] else match.end()
            after = closing(self.bare, opening)
            if match[2]:
                arrow = _ARROW.match(self.bare, after)
                if arrow is None:
                    continue
                body = arrow.end()
                if self.bare[body : body + 1] != "{":
                    end = self._expression_end(body)
                    found.append(Unit(self, match[2], match.start(), end))
                    continue
            else:
                # Skip a return type, which may itself contain braces only inside <> or ().
                body = self.bare.find("{", after)
                if body < 0:
                    continue
            found.append(Unit(self, match[1] or match[2], match.start(), closing(self.bare, body)))
        for match in _METHOD.finditer(self.bare):
            opening_brace = re.compile(r"\s*(?::[^{};=]*)?\{").match(self.bare, closing(self.bare, match.end()))
            if opening_brace is not None:
                name = match.start(1)
                found.append(Unit(self, match[1], name, closing(self.bare, opening_brace.end() - 1)))
        return tuple(sorted(found, key=lambda unit: unit.start))

    def _expression_end(self, start: int) -> int:
        index = start
        while index < len(self.bare):
            char = self.bare[index]
            if char in _PAIRS:
                index = closing(self.bare, index)
                continue
            if char in ";)]}":
                return index
            index += 1
        return index
