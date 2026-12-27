"""What several files say together: which function calls which, which fields a type declares, what comes from a client.

Still text, not a parser: a name is resolved to a function of the same file first, then to the only one of that name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

from gefi_model.profiles.typescript.source import SourceFile, Unit, closing

_COMMON = frozenset(
    {
        "add", "apply", "bind", "call", "catch", "create", "delete", "entries", "every", "exec", "filter", "find",
        "get", "has", "includes", "insert", "join", "json", "keys", "map", "next", "param", "parse", "push",
        "query", "reduce", "run", "send", "set", "slice", "some", "sort", "splice", "split", "test", "then",
        "update", "values"
    }
)  # fmt: skip
"""Method names of the standard library and of frameworks. Such a call is not followed."""
_CALL = re.compile(r"(\.\s*)?\b(\w+)\s*(?:<[\w\s,.\[\]|]*>)?\s*\(")
_KEYWORDS = frozenset(
    {"if", "for", "while", "switch", "catch", "return", "function", "await", "typeof", "new", "super", "constructor"}
)
_DEPTH = 4


@dataclass(frozen=True)
class Call:
    name: str
    start: int
    """Offset in the file."""
    end: int
    arguments: tuple[str, ...]
    receiver: str = ""
    """`postings` in `this.postings.insert(row)`."""


@dataclass(frozen=True)
class Declared:
    """An object type: its fields, and the text of each field's type."""

    name: str
    file: SourceFile
    fields: dict[str, str]


def split_top(bare: str, code: str) -> tuple[str, ...]:
    """Split at commas outside brackets."""
    parts, last, index = [], 0, 0
    while index < len(bare):
        if bare[index] in "([{":
            index = closing(bare, index)
            continue
        if bare[index] == ",":
            parts.append(code[last:index].strip())
            last = index + 1
        index += 1
    parts.append(code[last:].strip())
    return tuple(part for part in parts if part)


class Program:
    def __init__(self, files: tuple[SourceFile, ...]) -> None:
        self.files = files
        self._own: dict[tuple[str, int, int], tuple[str, str]] = {}
        self._calls: dict[tuple[str, int, int], tuple[Call, ...]] = {}
        self._classes: dict[tuple[str, str], tuple[int, int] | None] = {}
        self._reach: dict[tuple[str, int, int], tuple[Unit, ...]] = {}

    @cached_property
    def functions(self) -> dict[str, list[Unit]]:
        found: dict[str, list[Unit]] = {}
        for file in self.files:
            for function in file.functions:
                found.setdefault(function.name, []).append(function)
        return found

    @cached_property
    def units(self) -> tuple[Unit, ...]:
        """Every route and function. A function that is itself a route appears once, as the route."""
        found = []
        for file in self.files:
            routes = {(r.start, r.end) for r in file.routes}
            found += [*file.routes, *(f for f in file.functions if (f.start, f.end) not in routes)]
        return tuple(found)

    def own(self, unit: Unit, *, strings: bool = False) -> str:
        """The unit's text, with every named function and route inside it blanked. Offsets do not move."""
        key = (unit.file.path, unit.start, unit.end)
        if key not in self._own:
            bare, code = list(unit.bare), list(unit.code)
            for inner in (*unit.file.functions, *unit.file.routes):
                if unit.start < inner.start and inner.end <= unit.end:
                    for index in range(inner.start - unit.start, inner.end - unit.start):
                        if bare[index] != "\n":
                            bare[index] = code[index] = " "
            self._own[key] = ("".join(bare), "".join(code))
        return self._own[key][strings]

    def calls(self, unit: Unit) -> tuple[Call, ...]:
        key = (unit.file.path, unit.start, unit.end)
        if key not in self._calls:
            bare, code, found = self.own(unit), self.own(unit, strings=True), []
            for match in _CALL.finditer(bare):
                if match[2] in _KEYWORDS or (match.start(2) == 0 and unit.method is None):
                    continue
                if re.search(r"\bfunction\s*\*?\s*$", bare[: match.start(2)]) or (
                    unit.method and re.fullmatch(r"\w+\.\s*", bare[: match.start(2)])
                ):
                    continue  # The declaration, or `app.get(` itself.
                end = closing(bare, match.end() - 1)
                inside = (match.end(), max(match.end(), end - 1))
                arguments = split_top(bare[slice(*inside)], code[slice(*inside)])
                receiver = re.search(r"(\w+)[?!]?\s*$", bare[: match.start()]) if match[1] else None
                name = receiver[1] if receiver else ""
                found.append(Call(match[2], unit.start + match.start(2), unit.start + end, arguments, name))
            self._calls[key] = tuple(found)
        return self._calls[key]

    def resolve(self, name: str, at: SourceFile) -> Unit | None:
        known = self.functions.get(name, []) if name not in _COMMON else []
        here = [f for f in known if f.file is at]
        if here:
            return here[0]
        return known[0] if len(known) == 1 else None

    def target(self, call: Call, at: SourceFile) -> Unit | None:
        """The function a call reaches. `insert` or `get` counts only on an object of a class in the same file."""
        if call.name not in _COMMON or not call.receiver:
            return self.resolve(call.name, at)
        key = (at.path, call.receiver)
        if key not in self._classes:
            made = re.search(rf"\b{call.receiver}\s*(?::[^=;\n]+)?=\s*new\s+(\w+)", at.bare)
            body = re.search(rf"\bclass\s+{made[1]}\b[^{{]*", at.bare) if made else None
            self._classes[key] = (body.end(), closing(at.bare, body.end())) if body else None
        span = self._classes[key]
        if span is None:
            return None
        return next((f for f in at.functions if f.name == call.name and span[0] < f.start < span[1]), None)

    def handler(self, route: Unit) -> Unit:
        """The function a route names, as in `app.post("/x", refund(books))`, or the route itself."""
        named = re.search(r",\s*(?:this\.)?(\w+)\s*(?:\([^()]*\)\s*)?\)$", route.bare)
        if named is None or "=>" in route.bare:
            return route
        function = self.resolve(named[1], route.file)
        if function is None:
            return route
        return Unit(function.file, route.name, function.start, function.end, route.method, route.route)

    def reach(self, unit: Unit) -> tuple[Unit, ...]:
        """The unit and every local function it can call or pass on."""
        key = (unit.file.path, unit.start, unit.end)
        if key in self._reach:
            return self._reach[key]
        found: list[Unit] = [unit]
        frontier = [unit]
        for _ in range(_DEPTH):
            following = []
            for current in frontier:
                own = self.own(current)
                targets = [self.target(call, current.file) for call in self.calls(current)]
                passed = sorted(set(re.findall(r"[(,]\s*(?:this\.)?(\w+)(?=\s*[,)])", own)))
                for target in (*targets, *(self.resolve(name, current.file) for name in passed)):
                    if target and all((target.file, target.start) != (u.file, u.start) for u in found):
                        if target.start <= unit.start and unit.end <= target.end and target.file is unit.file:
                            continue  # the factory that contains this unit
                        found.append(target)
                        following.append(target)
            frontier = following
        self._reach[key] = tuple(found)
        return self._reach[key]

    def text(self, unit: Unit, *, strings: bool = False) -> str:
        return "\n".join(self.own(u, strings=strings) for u in self.reach(unit))

    @cached_property
    def callers(self) -> dict[tuple[str, int], list[tuple[Unit, Call]]]:
        found: dict[tuple[str, int], list[tuple[Unit, Call]]] = {}
        for unit in self.units:
            for call in self.calls(unit):
                target = self.target(call, unit.file)
                if target is not None:
                    found.setdefault((target.file.path, target.start), []).append((unit, call))
        return found

    def called_from(self, unit: Unit) -> list[tuple[Unit, Call]]:
        return self.callers.get((unit.file.path, unit.start), [])

    @cached_property
    def types(self) -> dict[str, Declared]:
        found: dict[str, Declared] = {}
        for file in self.files:
            for match in re.finditer(r"\b(?:interface\s+(\w+)[^{;=]*|type\s+(\w+)\s*=\s*)(?=\{)", file.bare):
                end = closing(file.bare, match.end())
                body, words = file.bare[match.end() + 1 : end - 1], file.code[match.end() + 1 : end - 1]
                fields, index = {}, 0
                field = re.compile(r"[\s;,]*(?:readonly\s+)?(\w+)\??\s*:\s*")
                while (name := field.match(body, index)) is not None:
                    index = name.end()
                    while index < len(body) and body[index] not in ";,\n":
                        index = closing(body, index) if body[index] in "([{" else index + 1
                    fields[name[1]] = words[name.end() : index].strip()
                found.setdefault(match[1] or match[2], Declared(match[1] or match[2], file, fields))
        return found

    def literals(self, declared: str, depth: int = 3) -> frozenset[str]:
        """The string values a type text allows, following named types."""
        values = set(re.findall(r"[\"']([^\"']*)[\"']", declared))
        if depth:
            for name in re.findall(r"\b[A-Z]\w*\b", declared):
                for file in self.files:
                    if match := re.search(rf"\btype\s+{name}\s*=\s*([^;{{]+?)(?:;|\n\s*\n|$)", file.code):
                        values |= self.literals(match[1], depth - 1)
        return frozenset(values)

    def parameters(self, unit: Unit) -> dict[str, str]:
        """Names of a function's parameters and the text of their types. Destructured parameters are left out."""
        opening = unit.bare.find("(")
        if opening < 0:
            return {}
        found = {}
        end = closing(unit.bare, opening) - 1
        chains = [(opening + 1, end)]
        # `(at) => (licence: Licence) => ...`
        if curried := re.compile(r"\s*(?::[^=]*)?=>\s*(?:async\s*)?(?=\()").match(unit.bare, end + 1):
            chains.append((curried.end() + 1, closing(unit.bare, curried.end()) - 1))
        for start, stop in chains:
            for part in split_top(unit.bare[start:stop], unit.code[start:stop]):
                if match := re.match(r"(?:(?:public|private|readonly)\s+)*(\w+)\??\s*(?::\s*(.*))?$", part, re.DOTALL):
                    found[match[1]] = (match[2] or "").strip()
        return found


__all__ = ["Call", "Declared", "Program", "split_top"]
