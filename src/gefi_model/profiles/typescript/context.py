"""What a reviewer needs to judge a change: the changed code as it was and as it is, and what surrounds it.

Nothing here decides whether the change is right. Every part has a limit, and what did not fit is named.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from gefi_model.profiles.typescript.change import GUARD_CALL, Note, review_change
from gefi_model.profiles.typescript.rules import Context, Hit, run_rules
from gefi_model.profiles.typescript.source import SourceFile, Unit

_AROUND = 12
_MAX_LINES = 220
_MAX_RELATED = 8
_MAX_RELATED_LINES = 80
_WORDS_OF_THE_LANGUAGE = frozenset({
    "if", "for", "while", "switch", "catch", "return", "await", "new", "function", "typeof", "super", "constructor",
    "async", "test", "describe",
})  # fmt: skip


@dataclass(frozen=True)
class Related:
    """Code elsewhere that uses the changed code or is used by it."""

    kind: Literal["called_by", "calls", "tested_by"]
    path: str
    name: str
    line: int
    text: str
    certainty: Literal["proven", "likely", "possible"]
    commit_sha: str | None = None
    """The commit it was read at, if that is not the commit under review."""

    def to_json(self) -> dict[str, Any]:
        return {key: value for key, value in vars(self).items() if value is not None}


class Relations(Protocol):
    def around(self, path: str, name: str, code: str) -> Sequence[Related]: ...


@dataclass(frozen=True)
class ChangedUnit:
    """One function, handler or stretch of top-level code that the change touches."""

    path: str
    name: str
    line_start: int
    line_end: int
    after: str
    before: str
    """Empty if the unit is new. It is then judged against its siblings, not against its past."""
    diff: str
    notes: tuple[Note, ...]
    hits: tuple[Hit, ...]
    related: tuple[Related, ...]
    sibling_guards: tuple[str, ...]
    """Guards that other handlers of the file call and this one does not."""

    @property
    def key(self) -> tuple[str, int]:
        return self.path, self.line_start

    def to_json(self) -> dict[str, Any]:
        numbered = [f"{n}: {t}" for n, t in enumerate(self.after.split("\n"), self.line_start)]
        return {
            "path": self.path, "name": self.name, "state": "changed" if self.before else "new",
            "code_after": numbered, "code_before": self.before, "diff": self.diff,
            "removed_or_weakened": [
                {"kind": n.kind, "line": n.line, "before": n.before, "after": n.after} for n in self.notes
            ],
            "rule_leads": [{"class": str(h.defect), "line": h.file.line(h.offset)} for h in self.hits],
            "guards_of_sibling_handlers": list(self.sibling_guards),
            "related": [r.to_json() for r in self.related],
        }  # fmt: skip


@dataclass(frozen=True)
class ChangeContext:
    units: tuple[ChangedUnit, ...]
    removed_files: tuple[str, ...]
    omitted: tuple[str, ...]
    files: Mapping[str, SourceFile] = field(repr=False)
    """The new version of every file given, by path."""


class FileRelations:
    """Relations by name within the files at hand. Every one is only possible: names are matched as text."""

    def __init__(self, files: Mapping[str, SourceFile]) -> None:
        self._files = files

    def around(self, path: str, name: str, code: str) -> list[Related]:
        found = []
        called = {w for w in re.findall(r"\b(\w+)\s*\(", code) if w not in _WORDS_OF_THE_LANGUAGE}
        for file in self._files.values():
            for unit in (*file.functions, *file.routes):
                if (file.path, unit.name) == (path, name):
                    continue
                uses = re.search(rf"\b{re.escape(name)}\s*\(", unit.bare) if re.fullmatch(r"\w+", name) else None
                kind: Literal["called_by", "calls", "tested_by"] | None = None
                if uses:
                    kind = "tested_by" if file.is_test else "called_by"
                elif unit.name in called:
                    kind = "calls"
                if kind:
                    text = _short(file.text[unit.start : unit.end])
                    found.append(Related(kind, file.path, unit.name, file.line(unit.start), text, "possible"))
        return found


def _short(text: str) -> str:
    lines = text.split("\n")
    return text if len(lines) <= _MAX_RELATED_LINES else "\n".join([*lines[:_MAX_RELATED_LINES], "[cut]"])


def _touched(before: SourceFile | None, after: SourceFile) -> list[int]:
    """Lines of the new version that differ, and for a deletion the line that now stands there."""
    if before is None:
        return [n for n, text in enumerate(after.text.split("\n"), 1) if text.strip()]
    old, new = before.text.split("\n"), after.text.split("\n")
    touched: list[int] = []
    for tag, _, _, j, m in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            # A blank line belongs to nothing. Where text was only removed, the line that follows stands for it.
            touched += [n for n in range(j + 1, m + 1) if new[n - 1].strip()] or [j + 1]
    return [n for n in touched if n <= after.line_count] or [after.line_count]


def _units(file: SourceFile, lines: list[int]) -> Iterator[tuple[str, int, int]]:
    """The largest handler or function of reasonable size around each line, or the lines near it."""
    spans = sorted(
        ((file.line(u.start), file.line(max(u.start, u.end - 1)), u.name) for u in (*file.routes, *file.functions)),
        key=lambda s: s[0] - s[1],
    )
    spans = [s for s in spans if s[1] - s[0] < _MAX_LINES]
    seen: list[tuple[int, int]] = []
    for line in lines:
        if any(a <= line <= b for a, b in seen):
            continue
        around = next((s for s in spans if s[0] <= line <= s[1]), None)
        first, last, name = around or (max(1, line - _AROUND), min(file.line_count, line + _AROUND), "")
        seen.append((first, last))
        yield name or f"lines {first}-{last}", first, last


def _twin(before: SourceFile | None, after: SourceFile, name: str, first: int, last: int) -> str:
    if before is None:
        return ""
    same = [u for u in (*before.routes, *before.functions) if u.name == name]
    if same:
        nearest = min(same, key=lambda u: abs(before.line(u.start) - first))
        return before.text[nearest.start : nearest.end]
    if any(u.name == name for u in (*after.routes, *after.functions)):
        return ""
    # Top-level code: the old lines that stood where these stand.
    old, new = before.text.split("\n"), after.text.split("\n")
    kept = [
        n
        for tag, i, k, j, m in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
        for n in range(i, k)
        if (first - 1 <= j + n - i < last if tag == "equal" else j < last and m >= first - 1)
    ]
    return "\n".join(old[n] for n in kept)


def _guards(units: Sequence[Unit]) -> set[str]:
    return {m.group().rstrip("( \t\n") for u in units for m in GUARD_CALL.finditer(u.bare)}


def understand(
    before: Mapping[str, str],
    after: Mapping[str, str],
    relations: Relations | None = None,
    context: Context | None = None,
    *,
    max_units: int = 60,
) -> ChangeContext:
    """Read a change. `before` and `after` hold the files that differ, and may hold others that help to read them."""
    old = {p: SourceFile(p, t) for p, t in before.items()}
    new = {p: SourceFile(p, t) for p, t in after.items()}
    notes, hits = review_change(before, after), run_rules(tuple(new.values()), context or Context())
    links = relations or FileRelations(new)
    units: list[ChangedUnit] = []
    omitted: list[str] = []
    for path, file in sorted(new.items()):
        previous = old.get(path)
        if file.is_test or (previous and previous.text == file.text):
            continue
        for name, first, last in _units(file, _touched(previous, file)):
            if len(units) >= max_units:
                omitted.append(f"{path}:{first}")
                continue
            code = file.lines(first, last)
            was = _twin(previous, file, name, first, last)
            own = [u for u in file.routes if u.name == name]
            guards = _guards([u for u in file.routes if u.name != name]) - _guards(own) if own else set()
            around = sorted(
                links.around(path, name, code), key=lambda r: ("proven", "likely", "possible").index(r.certainty)
            )
            if len(around) > _MAX_RELATED:
                omitted.append(f"{path}:{first}: {len(around) - _MAX_RELATED} related places")
            diff = difflib.unified_diff(was.split("\n"), code.split("\n"), "before", "after", lineterm="", n=2)
            units.append(
                ChangedUnit(
                    path=path,
                    name=name,
                    line_start=first,
                    line_end=last,
                    after=code,
                    before=was,
                    diff="\n".join(diff) if was else "",
                    notes=tuple(n for n in notes if n.path == path and first <= n.line <= last),
                    hits=tuple(h for h in hits if h.file.path == path and first <= file.line(h.offset) <= last),
                    related=tuple(around[:_MAX_RELATED]),
                    sibling_guards=tuple(sorted(guards)),
                )
            )
    return ChangeContext(tuple(units), tuple(sorted(set(old) - set(new))), tuple(omitted), new)


__all__ = ["ChangeContext", "ChangedUnit", "FileRelations", "Related", "Relations", "understand"]
